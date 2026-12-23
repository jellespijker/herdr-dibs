# The committed file never names a machine

`.herdr-dibs.toml` is shared with colleagues and often public, so it says what a job needs (amounts and general labels) and never where it runs. Machine names, ssh names and devices live in each person's own settings. `dibs` refuses a committed file that breaks this instead of warning, because a name that has been pushed cannot be taken back.
