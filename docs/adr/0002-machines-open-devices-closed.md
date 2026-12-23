# When the home cannot be reached, machines run and devices refuse

A fault in `dibs` must never stop all testing, so a job that only needs a machine runs anyway, with a warning: the worst result is a busy machine. A job that needs a device, such as a printer, refuses: two agents flashing one printer at once can damage it. `--even-if-offline` overrides this for one job.

A home that was there in the last quarter of an hour is waited for, two minutes at most, because then the network probably fails for a moment. Without a home at most two jobs per computer run at the same time: a long line that lost its home must not start all at once.
