# When the home cannot be reached, machines run and devices refuse

A fault in `dibs` must never stop all testing, so a job that only needs a machine runs anyway, with a warning: the worst result is a busy machine. A job that needs a device, such as a printer, refuses: two agents flashing one printer at once can damage it. `--even-if-offline` overrides this for one job.
