# Work counts for the cores it used, not for those it asks

A job that asks for cores mostly uses fewer: on a recorded day of 6,640 jobs, browser tests were given 2.1 cores and used 1.1, and builds were given 4.9 and used 3.7. The rest stood idle while others waited. So a job now counts for the most that the same work (project, kind and label) used in its last five runs of 20 seconds or longer, and never for more than it asks. It counts for that as long as it runs.

New work has no such past. It counts for one and a half times the most that the last twenty other pieces of work of its project and kind used, and for all it asks while fewer than five are known.

What it asks keeps three meanings: the count is never higher, the job is told that it may use it, and a machine that has less is never chosen. A job that needs a whole machine still gets one.

In a replay of that day the average wait went from 494 to 256 seconds, and it was shorter in each quarter of the day; 64 jobs instead of 149 gave up. Machines were too full for about 0.26 % of all work, against 0.07 % before. Those seconds are the simulator's; only the comparison counts.

## Considered

- **The middle of the last runs instead of the most**: the same waits, but machines too full twice as often.
- **New work for exactly what similar work used**: 15 % shorter waits instead of 6 %, but machines too full 2.5 times as often (six runs each), because now and then new work is much heavier than the rest.
- **Without the `idle` of a kind for work that is known**: a browser job that used 1.4 of its 2 cores counts for 1 where `idle = 1`. Counting all 1.4 made machines too full a third less often, but all waits 21 % longer (six runs each). Who wants that on one machine sets `idle = 0` there.
- **A new rule for whose turn it is**, which also counted what was used: it gained less, and made the busiest hours worse.
- **Asking agents to lower `--cores`**: done for days with a hint, and most jobs still asked too much.

- **Following what a running job uses at each moment**: a little shorter waits (231 seconds) and fewer moments that are too full, but then a job can count for more than it asks, and its place changes while it runs.

## Consequences

The cores that a person keeps free on a machine stay free by the count, not by a limit: a job that suddenly uses more than in its last runs, up to what it asks, takes them for a while. What it uses beyond its count is seen as other work there: once that is more than the kept cores, nothing new starts until it is over. Who wants fewer jobs there lowers the number of jobs of that machine.

The person's own computer (`by_request`) is the exception: there all jobs together have a real limit, `cores` minus `keep`, because the person works on it. A job that asked for 2 cores used 10 there.
