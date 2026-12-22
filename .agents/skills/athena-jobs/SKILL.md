---
name: athena-jobs
description: Use when the user asks to switch a background data job on or off, change how often it runs, run one now, set up or remove the operating-system schedule for the data jobs, or asks why a job failed or what the last checks found.
---

# Control the background data jobs

The data jobs (prices, derivatives, events, fundamentals, annual reports, valuation snapshot and the rest) keep Athena's stored data fresh. A supervisor runs each one when it is due, one at a time. Most use the network and some call a model, so change them only when the user asks. Run every command from the repository root; `AGENTS.md` has the access policy.

## The six commands

| The user wants | Run |
|---|---|
| To see every job: switch, gap, last run, next run, last error, the schedule and the last checks | `athena jobs list` (read-only) |
| A job on or off | `athena jobs on NAME` or `athena jobs off NAME` |
| A job to wait a different number of hours after a good run (0.25 to 744; the job's own default clears the change) | `athena jobs every NAME 24` |
| A job started now, in the background, also when it is switched off | `athena jobs run NAME` |
| The optional operating-system task that runs the due jobs while the dashboard is closed | `athena jobs schedule on`, `athena jobs schedule off`, `athena jobs schedule status` |

`NAME` is one of the names `athena jobs list` shows. Change switches with these commands, never by editing `.athena/jobs.json` by hand: the commands are the only writer, they check the values and they never overwrite a file they cannot read (they say which file, never its content). The supervisor reads the file at its next step; a run that is going is not stopped by `off`.

## Run now

`athena jobs run NAME` answers at once with `started` and a process id, or with a refusal that names the holder: `nse is held by pid 1234 (derivs)` (another job holds a lock this one needs) or `prices is already running (pid 1234, started by run now)`. Do not retry in a loop: wait for the holder, or look at `athena jobs list`. A job that is switched off runs once and stays off. If the answer says the job `may have started`, look at the list before asking again.

## The schedule

The schedule is off unless the user asks for it. `athena jobs schedule on` registers one task of the operating system (Task Scheduler on Windows, cron elsewhere) for this folder only. It runs `python -m athena.ops.supervisor --once` at 08:00 and 20:30 local time, which runs what is due and stops; it opens no port. `athena jobs schedule off` removes only this folder's task. The chat never sets it up, and neither should you without being asked.

## Reading what went wrong

- `last_error` is at most 300 characters, already redacted. It says what the exit meant (the exchange stalled, the model did not answer, a store was busy, another job held a lock) and the last line the job printed. `last_reason` `timeout` means the job ran past its own time limit.
- `fail_streak` counts failures in a row; the job backs off, doubling up to six hours.
- `checks` is the last health check of the data (`ok`, `warn` or `bad`, with one line per check). A finding there is not a failed job: the checks job succeeds when it ran.
- `python -m athena.ops.supervisor --list` prints the same rows as text, with any unresolved child process.

## Safety

- Never print keys or tokens; the commands never show them.
- A fix applies to every job, never to one name.
- Do not read, search within, edit or print environment files at any depth.
