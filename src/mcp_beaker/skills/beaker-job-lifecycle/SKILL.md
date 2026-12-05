---
name: beaker-job-lifecycle
description: The Beaker job lifecycle — submitting job XML, watching with bounded polling and ask-first retries, diagnosing failures from logs and results XML, cancel/clone, and the watchdog.
---

# The Beaker job lifecycle

A job contains one or more recipe sets; each recipe describes one
system: the distro to install (`distroRequires`), which systems
qualify (`hostRequires`), and an ordered list of `task`s to run. All
recipes in a recipeSet run simultaneously (multihost tests).

## Submit

Job XML essentials:

```xml
<job>
  <whiteboard>Human-readable description</whiteboard>
  <recipeSet>
    <recipe>
      <distroRequires>
        <distro_name op="=" value="Fedora-42"/>
        <distro_arch op="=" value="x86_64"/>
      </distroRequires>
      <hostRequires/>
      <task name="/distribution/check-install" role="STANDALONE"/>
    </recipe>
  </recipeSet>
</job>
```

Submit with `bkr job-submit` or the submit tool. `/distribution/install`
installs a distro; `/distribution/check-install` verifies it.

## Watch

`bkr job-watch` (or the watch tool) polls until the job settles.
Always bound the polling — pass a maximum poll count or timeout so a
watch cannot run forever. Ask-first retry semantics: when a failure
looks correctable, the watch ends with a suggested fix and nothing is
resubmitted unless you explicitly opt in; on supporting clients each
retry still asks for confirmation first.

## Diagnose

Fetch the per-recipe and per-task log URLs and the results XML
(`bkr job-results` or the tools) to see each task's Pass / Fail / Warn
/ Panic result, then pull the failing task's logs (console.log,
anaconda logs during install, task output).

## Cancel and clone

`bkr job-cancel` stops a running or queued job. `bkr job-clone`
resubmits an existing job's XML — optionally edited first — as a new
job.

## The watchdog

Every recipe has a watchdog that aborts it if it exceeds its timeout,
so a recipe stuck in Installing or Running past its deadline is
aborted rather than hung forever. For reservations, the watchdog is
the remaining hold time and can be extended.
