# dibs works out a time limit, and the job applies it

Jobs carry a time limit of their own, mostly one number for all work of a project. In three days 127 of 15,212 jobs were cut off by it, together 38 hours. For a part of them the number was too small, on a slower machine or because the work had grown; others had hung, and the same number let them hold a place far too long.

`dibs` knows how long the same work took. So each job gets `DIBS_LIMIT`: four times the longest of its last eight runs, at least 15 minutes, and twice as much where the work has not run on that machine yet. After a run that was cut off it is at least twice that time, up to an hour or three times the usual limit. Above an hour the limit is never more than twice the longest run. It is empty for new work. On the recorded jobs this would have ended 8 of 9,585 good runs.

The job applies it (`timeout "${DIBS_LIMIT:-1500}"`), never `dibs`: a long job is not ended by itself, because only its agent knows whether it still does something useful.

Agents often put a `timeout` around `dibs run` instead, to stay under the limit of their own shell tool: 118 times on one day. It counts the waiting too, and ends work half-way. `dibs` looks for such a `timeout` above itself, names it at once, and leaves the line just before it ends, so that the waiting is not lost. It also says when a fixed number inside the job is less than twice what the same work took. It changes neither.

## Considered

- **`dibs` ends the job**: it would work without a change in any script, but takes a decision that belongs to the agent.
- **A factor per machine from measured speeds**: more to compute and to explain, for work that nearly always has run on several machines.
- **Three times, or at least 10 minutes**: ends hung work a little sooner, but good runs two to three times as often.
