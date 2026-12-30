# Archive and restore, proven before the cycle

2026-12-31 01:25 EET, on the integration branch (`feat/harness-integration-2026-12-31`).

Two checks, both run before the real cycle so a failed restore is not discovered
after a candidate has been judged.

1. Local archive, on the working tree:

```
python -m arm versions --verify
gen3-2026-12-30: ok
gen4-2026-12-30: ok
gen5-2026-12-30: ok
gen6-2026-12-30: ok

python -m arm versions --restore gen6-2026-12-30 --to /tmp/restore-gen6
restored gen6-2026-12-30 to /tmp/restore-gen6: matches record True
```

2. Clean clone, no `.arm/` directory at all, materialised from the tagged commit:

```
git clone --branch feat/harness-integration-2026-12-31 https://github.com/zopair/ARM.git
cd /tmp/clean-clone && ls .arm          # no such file or directory
python -m arm versions --materialise gen6-2026-12-30 --to /tmp/mat-gen6
materialised gen6-2026-12-30 to /tmp/mat-gen6: 156 files d4159c394ac1
```

The fingerprint is not read out of the record: it is recomputed from the restored
bytes and then compared with the record. In the clean clone, against the record that
clone carries:

```
record   d4159c394ac128a64c12d03b2dab5d71d428db8b954e6d41caaab11175a38cd2
restored d4159c394ac128a64c12d03b2dab5d71d428db8b954e6d41caaab11175a38cd2
match    True
```

`arm.versions.restore` computes `tree_fingerprint(target)` over the restored tree
and compares that digest with the recorded one, and `materialise` returns a
fingerprint of what it wrote. `tests/test_versions_restore.py` pins the behaviour
that matters: a restore matches the record, a *tampered* restored tree produces a
different digest rather than the recorded value, and a restore into an existing
directory is refused.

So the version is retrievable from Git alone, without the local archive that
produced it, and the proof is a digest of the restored content rather than a claim.

What this proves: the accepted versions are not trapped in one working directory,
and the restore path the next generation depends on works today.

What it does not prove: anything about a new candidate. Nothing has been archived
since gen6, and no candidate has been judged since the provider's free limit refused
a cycle at 00:09.
