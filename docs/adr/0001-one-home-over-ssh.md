# One home reached over ssh, no server

Jobs start on several computers, so locks on the computer that starts them cannot be shared. One computer, the home, keeps the line in a folder; every `dibs` talks to a short-lived process there over its own ssh connection, and that process holds a file lock which the kernel frees when the connection ends.

## Considered Options

- **A server**: one more thing to install, secure and keep alive, and its failure would stop all work.
- **Locks on each shared machine**: no fair order between jobs that could run on any of them, and a job waits at one machine while another is idle. This is what the scripts did before.

## Consequences

- Without a home configured, the computer you work on is the home, through the same code.
- A lost connection looks like a dead job, so a place is kept for ten minutes while `dibs` reconnects. Time in which nobody reached the home does not count, and a job that is seen at work on its machine keeps its place longer.
- When a network fails, everybody loses the connection at once. So a waiting job never starts because of that; it comes back with the time it has waited. A job tells the home about itself again if the home no longer knows it, and then the home gives out no places for 25 seconds, until it has heard who still runs.
