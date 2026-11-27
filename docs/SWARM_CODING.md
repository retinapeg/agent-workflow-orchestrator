# Engineering tasks from Terminal

The desktop swarm accepts text-only tasks. For a Git change, the existing engineering controller can run enrolled checks in an isolated workspace, request an independent review, verify the combined staging commit and issue an approval record. The Terminal bridge reads that ledger and queues an explicitly scoped task.

Use this bridge with a dedicated engineering control home and a project already enrolled under the **manual** integration policy. It requires the existing `control` dependencies. Inspect the selected home before submitting. A controller already serving that home may pick up the task immediately using the enrolled legacy accounts and their billing settings. The desktop text worker's overage checks do not apply to those accounts.

```sh
python -m pip install -e '.[control]'
BUILD_HOME=/absolute/path/to/the/engineering-control-home
python -m agent_arena.control --home "$BUILD_HOME" build projects
python -m agent_arena.control --home "$BUILD_HOME" build project PROJECT
```

Use the project ID and revision from that output. Every requested path must be inside the project's existing scope. Repeating a request with the same key, revision and arguments returns its original task ID.

The bridge opens a current engineering ledger. If a historical home requires migration, it reports that prerequisite before changing any records. Use the owning controller's migration and backup procedure separately.

```sh
python -m agent_arena.control --home "$BUILD_HOME" build submit PROJECT \
  'Implement the requested change and satisfy the enrolled checks.' \
  --title 'Implement the reviewed change' --scope src/example.py \
  --revision PROJECT_REVISION --key reviewed-change-1
python -m agent_arena.control --home "$BUILD_HOME" build task PROJECT TASK
python -m agent_arena.control --home "$BUILD_HOME" build cancel PROJECT TASK \
  --revision TASK_REVISION
```

Project inspection shows the check names, project revision and tasks. Task inspection shows the task revision, attempts, check verdicts, artifact directories and staged approval candidate. Cancellation records the intention and signals any identifiable owned guardian. An ambiguous process identity produces an error. Reinspect the task for its terminal outcome.

Submission preserves the project policy and requires independent review. The bridge accepts mutations only for manually governed non-self projects. It has no command for approval, integration or starting a scheduler. With the controller offline, a submission remains queued. Starting the older scheduler operates **all enabled projects in that home** and can integrate changes into a source repository under a pre-existing `auto_local_main` policy, or process a queued publication. Keep that lifecycle under the operator's separate control. [Existing controller operation and approval flow](MOBILE_BUILD_CONTROL.md)

The offline bridge test uses a temporary project and local fake worker executables. It checks submission replay, scope validation, independent build/review stages, frozen verification, manual staging, revision conflicts, cancellation and rejection of automatic integration policy.

```sh
.venv/bin/pytest -q tests/control/test_build_cli.py
```
