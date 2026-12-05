---
name: beaker-system-condition
description: The Beaker system condition field (Automated, Manual, Broken, Removed) as scheduler eligibility, and how a loan differs from a reservation.
---

# System condition and loans

## Condition = scheduler eligibility

A system's condition says whether the scheduler may run jobs against
it. It is not a reservation right:

- **Automated** — working and available to the scheduler. The default
  state for systems in the general pool.
- **Manual** — working but deliberately excluded from scheduling, so
  a person can work on it job-free. Manual reservation
  (`bkr system-reserve`) requires this condition.
- **Broken** — not in a working state; needs administrator attention.
- **Removed** — no longer part of the inventory.

A Manual-condition system is never picked for scheduled jobs — that is
exactly what makes undisturbed hands-on work on it possible.

## Loan vs reservation

The two are frequently confused; they grant different things:

- A **reservation** claims a machine you can already use, giving you
  exclusive hands-on access for a duration.
- A **loan** is a temporary permission grant. The loan recipient may
  reserve, provision, and schedule on the system even without normal
  access to it, and while the loan is active only the recipient and
  the owner may use the system.

Typical manual flow on a system you cannot normally reserve:
loan (`bkr system-loan`) → reserve → work → release → return the loan
(`bkr system-return-loan`). Some Beaker instances allow this
borrow-then-reserve on Automated systems; upstream docs require
condition=Manual for a plain manual reservation.
