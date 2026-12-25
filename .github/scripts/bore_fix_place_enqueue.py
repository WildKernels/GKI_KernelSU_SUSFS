#!/usr/bin/env python3
"""Fixup for 5.10/5.15 BORE patches on trees older than the place_entity/enqueue_entity hunk context."""
import re, sys
from pathlib import Path

PLACE_TEMPLATE = r"""static void
place_entity(struct cfs_rq *cfs_rq, struct sched_entity *se, int flags)
{
	u64 vslice = 0, vruntime = avg_vruntime(cfs_rq);
	s64 lag = 0;

	se->slice = sysctl_sched_base_slice;

	/*
	 * Due to how V is constructed as the weighted average of entities,
	 * adding tasks with positive lag, or removing tasks with negative lag
	 * will move 'time' backwards, this can screw around with the lag of
	 * other tasks.
	 *
	 * EEVDF: placement strategy #1 / #2
	 */
	if (sched_feat(PLACE_LAG) && cfs_rq->nr_running) {
		struct sched_entity *curr = cfs_rq->curr;
		unsigned long load;

		lag = se->vlag;

		/*
		 * To preserve lag across the placement we have to compensate
		 * for the effect the new entity has on the weighted average:
		 *
		 *   vl_i = (W + w_i)*vl'_i / W
		 *
		 * (derivation in mainline v6.6 kernel/sched/fair.c)
		 */
		load = cfs_rq->avg_load;
		if (curr && curr->on_rq)
			load += scale_load_down(curr->load.weight);

		lag *= load + scale_load_down(se->load.weight);
		if (WARN_ON_ONCE(!load))
			load = 1;
		lag = div_s64(lag, load);
	}

@@TRACE@@
	se->vruntime = vruntime - lag;

	if (sched_feat(PLACE_REL_DEADLINE) && se->rel_deadline) {
		se->deadline += se->vruntime;
		se->rel_deadline = 0;
		return;
	}

#ifdef CONFIG_SCHED_BORE
	if (static_branch_likely(&sched_bore_key) &&
	    entity_is_task(se) && task_of(se)->rt.bore_ms.futex_waiting)
		goto vslice_found;
#endif
	vslice = calc_delta_fair(se->slice, se);
#ifdef CONFIG_SCHED_BORE
	if (static_branch_likely(&sched_bore_key))
		vslice >>= !!(flags & (ENQUEUE_INITIAL | ENQUEUE_WAKEUP));
	else
#endif
	/*
	 * When joining the competition; the existing tasks will be,
	 * on average, halfway through their slice, as such start tasks
	 * off with half a slice to ease into the competition.
	 */
	if (sched_feat(PLACE_DEADLINE_INITIAL) && (flags & ENQUEUE_INITIAL))
		vslice /= 2;

#ifdef CONFIG_SCHED_BORE
vslice_found:
#endif
	/* EEVDF: vd_i = ve_i + r_i/w_i */
	se->deadline = se->vruntime + vslice;

#ifdef CONFIG_SCHED_BORE
	if (static_branch_likely(&sched_bore_key) &&
	    static_branch_unlikely(&sched_credit_key) &&
	    entity_is_task(se) && (flags & ENQUEUE_WAKEUP) &&
	    !se->sched_delayed) {
		u64 credit = bore_credit_ns(task_of(se));

		if (credit && se->deadline > credit)
			se->deadline -= credit;
	}
#endif
}

"""


def detect_trace(hooks_path: Path):
    if not hooks_path.exists():
        return ""
    text = hooks_path.read_text()
    if "android_rvh_place_entity" not in text:
        return ""
    m = re.search(r"DECLARE_RESTRICTED_HOOK\(android_rvh_place_entity,.*?TP_PROTO\(([^)]*)\)", text, re.S)
    proto = m.group(1) if m else ""
    if "u64 *vruntime" in proto:
        return "\ttrace_android_rvh_place_entity(cfs_rq, se, !!(flags & ENQUEUE_INITIAL),\n\t\t\t\t       &vruntime);"
    if "u64 vruntime" in proto:
        return "\ttrace_android_rvh_place_entity(cfs_rq, se, !!(flags & ENQUEUE_INITIAL), vruntime);"
    return ""

def fix_place(s: str, trace: str) -> str:
    if "place_entity(struct cfs_rq *cfs_rq, struct sched_entity *se, int flags)" in s:
        return s
    starts = []
    for pat in ("static void check_spread(struct cfs_rq *cfs_rq, struct sched_entity *se)",
                "static inline bool entity_is_long_sleeper(struct sched_entity *se)",
                "static void\nplace_entity(struct cfs_rq *cfs_rq, struct sched_entity *se, int initial)"):
        k = s.find(pat)
        if k != -1:
            starts.append(k)
    if not starts:
        return s
    start = min(starts)
    end = s.find("static void check_enqueue_throttle", start)
    if end == -1:
        raise SystemExit("bore fix: check_enqueue_throttle not found")
    body = PLACE_TEMPLATE.replace("@@TRACE@@", trace).rstrip() + "\n\n"
    return s[:start] + body + s[end:]

def fix_enqueue(s: str) -> str:
    # remove any leftover check_spread() calls
    s = re.sub(r"^[ \t]*check_spread\([^\n]*\);\n", "", s, flags=re.M)
    old = ("\tupdate_cfs_group(se);\n"
           "\taccount_entity_enqueue(cfs_rq, se);\n\n"
           "\tif (flags & ENQUEUE_WAKEUP)\n"
           "\t\tplace_entity(cfs_rq, se, 0);\n")
    new = ("\t/*\n"
           "\t * XXX update_load_avg() above will have attached us to the pelt sum;\n"
           "\t * but update_cfs_group() here will re-adjust the weight and have to\n"
           "\t * undo/redo all that. Seems wasteful.\n"
           "\t */\n"
           "\tupdate_cfs_group(se);\n\n"
           "\t/*\n"
           "\t * Now that the weight has been updated, place a non-running entity so\n"
           "\t * that lag is preserved with the new weight.\n"
           "\t */\n"
           "\tif (!curr)\n"
           "\t\tplace_entity(cfs_rq, se, flags);\n"
           "\taccount_entity_enqueue(cfs_rq, se);\n")
    if old in s:
        s = s.replace(old, new, 1)
    return s

def fix_futex(repo: Path) -> bool:
    core = repo / "kernel/futex/core.c"
    old = repo / "kernel/futex.c"
    if core.exists():
        return False
    if not old.exists():
        return False
    s = old.read_text()
    if "current->rt.bore_ms.futex_waiting" in s:
        return False
    pat = ("\t\tif (!timeout || timeout->task)\n"
           "\t\t\tfreezable_schedule();\n")
    rep = ("\t\tif (!timeout || timeout->task) {\n"
           "#ifdef CONFIG_SCHED_BORE\n"
           "\t\t\tcurrent->rt.bore_ms.futex_waiting = true;\n"
           "#endif\n"
           "\t\t\tfreezable_schedule();\n"
           "#ifdef CONFIG_SCHED_BORE\n"
           "\t\t\tcurrent->rt.bore_ms.futex_waiting = false;\n"
           "#endif\n"
           "\t\t}\n")
    if pat not in s:
        print("bore_fix_place_enqueue: futex pattern not found (skipped)")
        return False
    old.write_text(s.replace(pat, rep, 1))
    print("bore_fix_place_enqueue: hooked legacy kernel/futex.c wait schedule")
    return True

def fix_reweight(repo: Path) -> bool:
    shp = repo / "kernel/sched/sched.h"
    fairp = repo / "kernel/sched/fair.c"
    if not shp.exists() or not fairp.exists():
        return False
    sh = shp.read_text()
    f = fairp.read_text()
    if "reweight_task(struct task_struct *p, int prio)" not in sh:
        return False
    old = ("#ifdef CONFIG_SCHED_BORE\n"
           "\t{\n"
           "\t\tstruct load_weight lw;\n"
           "\n"
           "\t\tload_weight_of_prio_bore(effective_prio_bore(p), &lw);\n"
           "\t\treweight_task(p, &lw);\n"
           "\t}\n"
           "#endif")
    new = ("#ifdef CONFIG_SCHED_BORE\n"
           "\treweight_task(p, effective_prio_bore(p));\n"
           "#endif")
    if old in f:
        fairp.write_text(f.replace(old, new, 1))
        print("bore_fix_place_enqueue: normalized reweight_task call for int-prio 5.10 API")
        return True
    return False

def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: bore_fix_place_enqueue.py kernel/sched/fair.c [include/trace/hooks/sched.h]")
    fair = Path(sys.argv[1])
    repo = fair.resolve().parents[2]
    hooks = Path(sys.argv[2]) if len(sys.argv) > 2 else repo / "include/trace/hooks/sched.h"
    s = fair.read_text()
    trace = detect_trace(hooks)
    orig = s
    s = fix_place(s, trace)
    s = fix_enqueue(s)
    if s != orig:
        fair.write_text(s)
        print("bore_fix_place_enqueue: patched old-tree place_entity/enqueue_entity")
    else:
        print("bore_fix_place_enqueue: place/enqueue already up to date")
    fix_futex(repo)
    fix_reweight(repo)

if __name__ == "__main__":
    main()
