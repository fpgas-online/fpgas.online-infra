# What CI does with a change

**You pushed a change to this repository and want to know what CI does with it, why a run is red, or when the
Raspberry Pis will run it.** You need read access to the repository on GitHub, and nothing else.

Three things to know first:

- A green pull request has been tested on a virtual gateway and a virtual Pi. Nothing real has changed.
- A merge to `main` changes one thing by itself: which Pi image a deploy will fetch.
- The gateways and the Pis change only when somebody runs the playbook: [deploying](gateway/deploy.md) and
  [updating the NFS root](netboot/update-root.md).

## The jobs

There are two workflows. Both run on every pull request and on every push to `main`. A new push to a pull request
cancels the run before it.

| Workflow | Job | What it does |
|---|---|---|
| [Lint](../.github/workflows/lint.yml) | `ansible-lint` | `yamllint`, then `ansible-lint`. Both block the merge. |
| | `pytest` | The unit tests in `tests/`. |
| [VM Integration Tests](../.github/workflows/vm-test.yml) | `nfsroot / stages` | Rebuilds the Raspberry Pi OS stages the image starts from. Only on schedules and from-scratch runs; otherwise "skipped", which is right. |
| | `nfsroot / build` | Makes the Pi's NFS root from your checkout and publishes it as `ghcr.io/fpgas-online/nfsroot:ci-<run id>`. |
| | `Server + Pi PXE Boot` | Runs `site.yml` on a virtual gateway, which fetches that image. A virtual Pi netboots from it. Then both verify playbooks run. |
| | `Promote to bookworm-armhf` | Only on `main`, and only when the two jobs above it passed: points the tag a deploy uses at this image. |

`build` and `Server + Pi PXE Boot` start together. The gateway's fetch retries until the image is there, so retries
of that task in the log are normal while the build is running.

## Which image a run tests

The build picks the first of these that applies:

1. **Reuse.** The files that shape the image are the same as in an image already built in this clock hour (UTC).
   That image gets this run's tag. [`nfsroot_inputs.py`](../tests/ci/nfsroot_inputs.py) holds the list of files.
2. **Warm build.** The roles run on top of the image `main` promoted last. This is the usual case.
3. **Build from a stage.** The roles run on a fully upgraded Raspberry Pi OS. This happens when a warm build is not
   possible, and on clean builds.

So a pull request that changes no image input still boots a real image, the one `main` would boot.

## Scheduled runs

The same workflow also runs on a schedule, so that the image picks up new packages between merges. The first
scheduled run after the base stage is a day old downloads Raspberry Pi OS again and builds everything on it. That
proves a clean build still works, and drops whatever a chain of warm builds has left behind.

GitHub starts scheduled runs late and skips many. Do not count on a particular hour.

## When a run is red

| What failed | Where to look |
|---|---|
| `ansible-lint` | The job log names file, line and rule. Run `uv run yamllint -c .yamllint.yml ansible/` in the repository, then `uv run ansible-lint` in `ansible/`. |
| `pytest` | Run `uv run pytest -q tests`. A test that says "skipped" on your machine names the tool or the variable it is missing; [lint.yml](../.github/workflows/lint.yml) shows what CI installs and sets. |
| `nfsroot / build` | The failed Ansible task in the job log. |
| `Server + Pi PXE Boot`, while `site.yml` runs | The failed Ansible task in the job log. If it is the image fetch, look at `nfsroot / build` first. |
| `Server + Pi PXE Boot`, after that | The end of the job log has the last lines of both serial consoles. The whole consoles are in the run's `serial-logs` artifact. |
| `Promote to bookworm-armhf`, cancelled | Nothing to do: a newer run took its place. |

To try the same image on your own machine, use the tag of the failed run:

```console
$ uv run tests/vm/run_tests.py --phase all --keep-vm \
    --nfsroot-image ghcr.io/fpgas-online/nfsroot:ci-<run id>
```

The README says [what that needs installed](../README.md#test-qemu-vms).

## What CI does not test

The virtual Pi has no FPGA board, no camera and no PoE switch behind it. A change to those parts is proven only on a
real Pi, with `verify-pi.yml` after a deploy.
