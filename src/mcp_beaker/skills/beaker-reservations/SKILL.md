---
name: beaker-reservations
description: Holding a Beaker machine for hands-on work — job-based reservation with /distribution/reservesys, manual reservation, reading the hold state, and extending the watchdog.
---

# Holding a Beaker machine

Two ways to claim a system for manual work, and how to read the job
state while it is held.

## Job-based reservation (the usual path)

Submit a job whose recipe installs a distro and then reserves the
system. The scheduler picks any free system matching `hostRequires`,
installs it, and holds the machine for the duration the recipe asks
for:

- a `<reservesys duration="86400"/>` element on the recipe, or
- a final `<task name="/distribution/reservesys">` with a
  `RESERVETIME` param (seconds). `when="onfail"` reserves only when an
  earlier task failed; `when="always"` reserves unconditionally.

The recipe holds the system until the reservation is released or
expires. The watchdog shows the remaining hold time.

## Running IS success

A reservesys job stays **Running** for the entire hold — Running is
the success state here. The job only reaches Finished when the
reservation is released or expires, so do not wait for job-Finished on
a reservation job. Once the install task has passed, treat recipe
Running plus a Pass result on the reservesys task as "the machine is
mine".

## Manual reservation (outside a job)

`bkr system-reserve` (or the reserve tool) requires the system's
condition to be **Manual** — upstream Beaker documents this. Some
instances also let you reserve an Automated system if you loan it
first (borrow-then-reserve); the error message says so when that
applies. See the beaker-system-condition skill for loan semantics.

## Extending a hold

A watchdog aborts any recipe that exceeds its timeout, which ends the
reservation early. Extend it (`bkr watchdog-extend` or the
extend-watchdog tool) for a recipe you hold when you need more time.
