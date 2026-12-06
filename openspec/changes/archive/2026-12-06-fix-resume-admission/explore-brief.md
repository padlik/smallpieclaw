# ARCH-01: planning baseline

Source: ARCH-01 in the December 3 audit backlog and the December 5 ARCH-01 design draft. The durable contract is the [resume requirement](../../specs/llm-error-recovery/spec.md#requirement-resume-command-for-eligible-checkpoint-recovery).

- One bot owns one interactive session. Authorized IDs are aliases, not separate sessions; sender identity still owns ordinary deferred messages and their Run/Discard controls.
- `/resume` preserves existing eligible listing and selection. A selected checkpoint trace travels from the command through the Telegram runner to the existing controller entry point. The runner reserves the shared **operator turn** gate before announcing “Resuming.” Telegram admission is not checkpoint or model admission.
- Busy `/resume` or `/resume N`: existing busy response, no announcement, no dispatch or deferral. Failed pre-dispatch reply: release the gate, no dispatch, checkpoint unchanged, no reference carried into a later request. Missing or inadmissible checkpoint at controller admission: refuse; never start the saved goal as a new prompt.
- Ordinary prompts retain sender-owned deferral; capture each sender’s pending offer at release and send to that sender outside the gate. `/reset` and `/compress` share the gate; `/stop` and confirmation callbacks do not wait on it. Keep authorization, controller ownership and retirement, and **scheduled runs** unchanged.
- Rejected approaches: retain the per-sender resume stash (request and checkpoint can diverge); put Telegram admission in the controller/store (mixes distinct policies); add separate alias sessions (incompatible with one shared controller).
- Open product questions: none for the approved scope. Future alias isolation and first-decision-wins confirmation handling are separate work.
