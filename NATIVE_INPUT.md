# Native Chromium held input evidence

Before dispatch, check the normalized inventory from the current provider
observations with `python3 -B native-preflight.py < INVENTORY_JSON`. Record
each actual attached desktop with its own `desktop_id` and comparable
`native_input_id`. The latter is a field in this project's inventory format.
Derive it from the canonical native input target observed through the
supported provider, or use consistent private references to those targets.
Reuse the same reference wherever the underlying target is the same.
Leave it absent when the provider exposes only a saved environment, browser
tab, or desktop label without an independently verified input target.
Keep provider receipts and secrets out of the inventory output.
The check declines a handle shared by multiple desktop IDs and conflicting
handle observations for a single desktop. Confirm the original live
receipts separately, including target and authorization, before dispatch.
[Codex Cloud Desktop and Computer Use](https://learn.chatgpt.com/docs/browser#use-the-cloud-browser-or-computer)

Put `native_input.py` alongside `social-fixture.py` on each target. Run `social-fixture.py native-directory PROOF_PATH` and `social-fixture.py native-jobs PROOF_PATH` in fresh, separate authorized targets. Use a fresh directory per run and retain `proof`, `proof.inputs`, `proof.native-events`, `proof.native-run`, `proof.native-result` and `proof.native-state` together for each target. The fixtures record browser-trusted primary pointer and printable key down/up events with the Chromium event clock. They stamp the input, saved selection and final result with that fixture's run ID and refuse to start a new run against prior evidence.

Use actual key presses for `Lantern` and both `Atlas Curator` searches. Paste or field value assignment may produce valid form text without creating a key hold. To obtain measurable input overlap, begin the first searches together and hold their first printable keys for a bounded duration while preserving a single character per hold. Coordinate the pointer clicks the same way. Preserve the provider receipts tying both tool calls to two independently addressable, authorized native desktops and to the same test run.

Verify the two exports together:

```sh
python3 -B native_input.py DIRECTORY_EXPORT JOB_EXPORT --clock-error-ms MEASURED_BOUND
```

For the native run, add `--target-inventory INVENTORY_JSON` to either clock
mode. Add a top-level `workspaces` object to the private inventory used for
preflight. Its keys are `native-directory` and `native-jobs`. Each record
contains the exact export's `run_id` from `proof.native-run`, the
`desktop_id`, and the comparable `native_input_id` from the supported
native input receipt for that run. Keep the underlying receipts separately.
The verifier checks that the exported run IDs and assigned targets match,
that each selected target is eligible, and that the runs use different
targets. It reports `recorded_native_targets_match_runs` for that match.
Review the original provider receipts to establish which target actually
received the native calls. The checker leaves provider provenance unverified.

The verifier requires the exact persisted selections, reopened outcomes and typed prefixes. It checks that these records and the held-input trace belong to the same fixture run and requires positive conservative overlap for both types of holds. Use an independently measured bound on each browser's absolute clock error during the run. Include event timestamp resolution and clock drift. A nominal overlap within that uncertainty fails the held-input check. The older pointer log records HTTP receipt order and remains available for diagnostics. Earlier exports without the application-state file remain evidence of a same-process reopen.

After both workflows and clock samples are finished, stop only the two fixture processes. Start each again against its own evidence directory with the same command plus `--reopen`. Read each refresh URL from its own `proof.port`. Open `/` on the directory and `/?application=atlas` on the job board. Verify that the two intended people show **Following**, the decoy shows **Not following**, and the separate job board still shows **Shortlisted: Atlas Curator (AT-17)**. This mode renders saved state from disk and serves only reads. It leaves the original result and input evidence intact.

For separate desktops with different clock offsets, open `/native-clock` on each fixture before and after the workflow and use the **Sample browser clock** button. Bracket each click and its screenshot readback with timestamps from one independently controlled reference clock. Use the same continuous reference clock for both workspaces. Record the clock values as integer microseconds. The page presents the workspace, fresh run ID and Chromium timestamp and keeps these clicks out of the workflow trace.

Save a private JSON file with a top-level `reference` label and a `workspaces` object keyed by `native-directory` and `native-jobs`. Each workspace entry has its exact `run_id`, two triples named `before` and `after`, and `allowance_us`. A triple contains the reference reading taken before the click, the browser value displayed by the click, and the reference reading taken after observing the new value, in that order. The positive allowance must bound event timestamp resolution and any additional clock drift or steps over the full capture. If you cannot substantiate that allowance, the samples do not establish overlap. Preserve the underlying clock observations and screenshots locally.

```sh
python3 -B native_input.py DIRECTORY_EXPORT JOB_EXPORT --clock-evidence CLOCK_JSON
```

The verifier rejects missing, crossed and nonbracketing samples. It subtracts the full timestamp uncertainty for each workspace, including the reference observation windows. The operator must independently verify the common clock, sample provenance and allowance. A screenshot round trip can be wide enough that the resulting overlap is inconclusive.

Browser trust describes an event as seen by Chromium. Review the original Codex tool receipts separately to verify native provider provenance, target isolation and no Mac pointer use. An offline pass alone establishes fixture evidence, and a missing attachment cannot satisfy native acceptance. Run the local verifier regression with `python3 -B native-input-self-test.py`. Add `--http` to also exercise the real fixture entry point and read-only restart over disposable loopback ports.
