# herdr-dibs

Shares one person's computers and devices between all the scripts, agents and timers that want to use them. It decides whose turn it is; the work itself belongs to whoever asked.

## Language

### What is shared

**Resource**:
Anything that is shared: a **Machine** or a **Device**.
_Avoid_: Target, asset

**Machine**:
A computer that runs **Jobs**, with a limited amount of cores, memory and graphics card.
_Avoid_: Host, node, server, runner

**Device**:
Something a **Job** uses but that does not run it, such as a printer.
_Avoid_: Peripheral, hardware

**Label**:
A general property of a **Resource**, such as "nvidia" or "printer", by which a **Job** can ask for it without naming it.
_Avoid_: Tag, capability

### Who asks

**Job**:
One command that needs one or more **Resources** while it runs.
_Avoid_: Task, run, workload

**Kind**:
A named preset of what a **Job** needs, such as "build" or "browser".
_Avoid_: Type, profile, class

**Project**:
The body of work a **Job** belongs to. Turns are shared equally between projects, whatever their size.
_Avoid_: Client, tenant, owner

**Same work**:
**Jobs** with the same **Project**, **Kind** and label. Only these are compared between **Machines**.
_Avoid_: Benchmark, test case

### Whose turn it is

**Place**:
What a **Job** holds on a **Resource** while it runs.
_Avoid_: Slot, lock, claim, lease (herdr-kanban uses "claim" for tickets)

**Hold**:
A **Place** on a **Device** kept for a set time without a running **Job**, for use that outlives the command that started it, such as a print.
_Avoid_: Reservation, booking

**Line**:
The **Jobs** that are waiting for a **Place**, in the order in which they will get one.
_Avoid_: Queue, backlog

**Home**:
The one computer that keeps the **Line** and knows who holds which **Place**.
_Avoid_: Server, master, coordinator

**Overdue**:
Said of a **Job** that has held its **Place** longer than its **Kind** normally takes. It is shown, never ended automatically.
_Avoid_: Expired, stale, timed out

### What is learned

**History**:
What is kept of every **Job** that ran: how long it took and waited, and what it used. Never its command.
_Avoid_: Log, telemetry, metrics

**Suggestion**:
What the **History** says about where a **Kind** of **Job** runs best, or how much it needs. It changes nothing by itself.
_Avoid_: Rule, optimisation
