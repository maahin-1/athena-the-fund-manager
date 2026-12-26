# Names removed from these records

On 2026-12-26 the local Windows account name in file paths was replaced with `USER`, and the
computer name with `HOSTNAME`, in the files under `docs/`. Nothing else in them was changed.

One file still has the account name: `baselines/wp07-2026-11-15/scripts/guard.setup.v3.mjs`. The web
gate in CI checks its checksum to show that the old approved file has not changed, so it was left as
it was.

Some records here store SHA-256 checksums of other records. Those checksums were not
recalculated: they describe the files as they were before this change. The earlier contents are
in the git history.
