## Learnings lane: `demo`

**Merge method: rebase merge** (one commit per cluster). Do not squash or merge-commit.

### Shipped

- `L1`
  - `R1` (done) text of R1 [skills/demo/SKILL.md:7]
    > quote of R1
  - `R2` (already_present) text of R2 [skills/demo/SKILL.md:7]
    > quote of R2

Requirement-Ids: R1

### Not shipped

- `L2` (dropped): R4 not done: verifier said invalid
- `L3` (stale): already_present

---

### What happens next

The lane reads what you do with this PR on the next kick. Comments alone are not read.

- **Merge** (rebase merge): each shipped requirement's quote is checked in the file at the merged commit. Learnings that pass are marked applied; any that fail go back to eligible.
- **Close**: counts as a failed run. The learnings go back to eligible with your close comment saved and shown to the drafter next time; the target waits 7 days; after 3 failed runs a learning goes to needs-human-review.
- **Comment, then add the `changes-requested` label**: your comments become a new learning, and the label is removed.
