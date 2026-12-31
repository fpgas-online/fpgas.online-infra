# What CI does with a change

**You pushed a change to this repository and want to know what CI does with it, why a run is red, or when the
Raspberry Pis will run it.** You need read access to the repository on GitHub, and nothing else.

Three things to know first:

- A green pull request has been tested on a virtual gateway and a virtual Pi. Nothing real has changed.
- A merge to `main`, and each scheduled run of `main`, can change one thing by itself: which Pi image a deploy will
  fetch.
- The gateways and the Pis change only when somebody runs the playbook: [deploying](gateway/deploy.md) and
  [updating the NFS root](netboot/update-root.md).

## The jobs

Two workflows, Lint and the VM tests, run on every pull request to `main` and on every push to `main`. The VM tests
also run on a schedule, and by hand from the Actions page. A third, Gateway API, runs only when a file it tests
changes. They are on a pull request's **Checks** tab, and on the repository's
[Actions page](https://github.com/fpgas-online/fpgas.online-infra/actions) for `main`. In the VM tests, a new push to
a pull request cancels the run before it; runs on `main` do not cancel each other.

A red job does not stop a merge: GitHub has no required checks on `main`. Merging only a green pull request is our
rule.

| Workflow | Job | What it does |
|---|---|---|
| [Lint](../.github/workflows/lint.yml) | `ansible-lint` | `yamllint`, then `ansible-lint`. A finding of either fails the job. |
| | `pytest` | The unit tests in `tests/`. |
| [Gateway API](../.github/workflows/gateway-api.yml) | `container` | Turns the role `gateway_api` on and off in a container. Only when the role, or a file that this test reads, changes. |
| [VM Integration Tests](../.github/workflows/vm-test.yml) | `nfsroot / stages` | Rebuilds the Raspberry Pi OS stages the image starts from. Only on schedules and from-scratch runs; otherwise "skipped", which is right. |
| | `nfsroot / stages again` | The same stage rebuild on another machine. Only when GitHub gave `stages` a machine that cannot run 32-bit ARM programs: `stages` then passes with a warning and builds nothing, and `build` waits for this job. Otherwise "skipped", which is right. |
| | `nfsroot / stages again 2` | The same again on a third machine. Only when `stages again` got such a machine too, and passed with a warning. Otherwise "skipped", which is right. |
| | `nfsroot / build` (this job and the ones above and below are in [nfsroot-build.yml](../.github/workflows/nfsroot-build.yml)) | Makes the Pi's NFS root from your checkout and publishes it as `ghcr.io/fpgas-online/nfsroot:ci-<run id>`. |
| | `nfsroot / build again` | The same build on another machine. Only when GitHub gave `build` a machine that cannot run 32-bit ARM programs: `build` then passes with a warning and builds nothing. Otherwise "skipped", which is right. |
| | `nfsroot / build again 2` | The same build on a third machine. Only when `build again` got such a machine too, and passed with a warning. Otherwise "skipped", which is right. |
| | `Server + Pi PXE Boot` | Runs `site.yml` on a virtual gateway, which fetches that image. A virtual Pi netboots from it. Then both verify playbooks run. |
| | `Promote to bookworm-armhf` | Only on `main`, and only when the two jobs above it passed: points the tag a deploy uses at this image. If a newer image already has the tag, the job passes and leaves it. |

`build` and `Server + Pi PXE Boot` start together. The gateway's fetch retries until the image is there, so retries
of that task in the log are normal while the build is running. If the build fails or is cancelled instead,
`Server + Pi PXE Boot` stops at once with an error that names the build job
([`nfsroot_wait_guard.py`](../tests/ci/nfsroot_wait_guard.py)): look at that job.

## Which image a run tests

The build picks the first of these that applies:

1. **Reuse.** The files that shape the image are the same as in an image already built in this clock hour (UTC).
   That image gets this run's tag. [`nfsroot_inputs.py`](../tests/ci/nfsroot_inputs.py) holds the list of files.
2. **Warm build.** The roles run on top of the image `main` promoted last. This is the usual case.
3. **Build from a stage.** The roles run on a fully upgraded Raspberry Pi OS. This happens when a warm build is not
   possible, and on clean builds.

So every pull request boots a complete image on the virtual Pi, also one that changes nothing in the image.

## Scheduled runs

The same workflow also runs on a schedule, so that the image picks up new packages between merges. The first
scheduled run after the base stage is a day old downloads Raspberry Pi OS again and builds everything on it. That
proves a clean build still works, and drops whatever a chain of warm builds has left behind.

GitHub starts scheduled runs late and skips many. Do not count on a particular hour.

## When a run is red

| What failed | Where to look |
|---|---|
| `ansible-lint` | The job log names file, line and rule. Run `uv run yamllint -c .yamllint.yml ansible/` in the repository. Then run `uv run ansible-galaxy collection install -r requirements.yml` once, and `uv run ansible-lint` in `ansible/`. Without the collections `ansible-lint` leaves playbooks out and can pass here while CI fails. |
| `pytest` | Run `uv run pytest -q tests`. A test that says "skipped" on your machine names the tool or the variable it is missing; [lint.yml](../.github/workflows/lint.yml) shows what CI installs and sets. The container test of `gateway_api` is not in this job. In CI a skipped test fails the job. |
| `nfsroot / stages again 2` or `nfsroot / build again 2` at "Check that this machine runs 32-bit ARM programs" | If the log says `This runner cannot run 32-bit ARM programs either`, GitHub gave the job the third machine in a row without 32-bit support: run the failed jobs again. |
| `nfsroot / stages` | The job log. It downloads Raspberry Pi OS and its packages: if a server did not answer, run it again. |
| `nfsroot / build`, `nfsroot / build again` or `nfsroot / build again 2` | The failed Ansible task in the job log. |
| `Server + Pi PXE Boot`, at "Install qemu-rpi packages" | The log names the installed version and the fix it lacks: the package repository of [rpi-qemu](https://github.com/fpgas-online/rpi-qemu) has an older build, or did not answer. |
| `Server + Pi PXE Boot`, with "The Pi root build failed" | The build job the error names. |
| `Server + Pi PXE Boot`, while `site.yml` runs | The failed Ansible task in the job log. If it is the image fetch, look at `nfsroot / build` first. |
| `Server + Pi PXE Boot`, after that | The end of the job log has the last lines of each serial console: the gateway's, the Pi's and its boot loader's. The whole consoles are in the run's `serial-logs` artifact. |
| `Promote to bookworm-armhf`, cancelled | Nothing to do: a newer run took its place. |
| `Promote to bookworm-armhf`, failed | The job log. The tag still points at the image before this one, so a deploy does not get this change until a later run passes. |

To try the same image on your own machine, use the tag of the failed run:

```console
$ uv run tests/vm/run_tests.py --phase all --keep-vm \
    --nfsroot-image ghcr.io/fpgas-online/nfsroot:ci-<run id>
```

The README says [what that needs installed](../README.md#test-qemu-vms).

## What CI does not test

The virtual Pi has no FPGA board, no camera and no PoE switch behind it. A change to those parts is proven only on a
real Pi, with `verify-pi.yml` after a deploy.
