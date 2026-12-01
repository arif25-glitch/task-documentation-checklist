---
name: checklist
description: Record pass/fail verdicts with screenshot evidence in the checklist app.
---

# Checklist app

The app runs on the VPS at `http://127.0.0.1:8090` (tailnet: `http://hermes-vps:8090`).
Drive it with the `checklist` CLI over SSH; use the HTTP API only when the CLI cannot
express the change. Never write `data.db` directly.

## Workflow

1. `checklist lists` — find the list id for the plan you are testing.
2. `checklist items <list>` — see pending items and their ids.
3. Run the check. Capture a screenshot of the result.
4. `checklist pass <id>` or `checklist fail <id>`, then `checklist attach <id> <png>`.
5. Never mark an item pass without an attachment unless the check has no visual output.

## Rules

- Do not delete lists or items without being asked.
- Do not edit `data.db` directly; the CLI and API are the interface.
- Report the item ids you changed so the human can verify them in the UI.
- Leave items `pending` until you have actually run the check. A verdict is evidence, not
  an opinion.

## Useful calls

```sh
checklist lists                                   # lists and pass/fail counts
checklist items 6                                 # items in list 6
checklist add 6 "text" -s Auth                    # add to section "Auth"
checklist pass 42 / fail 42 / reset 42            # verdicts
checklist attach 42 shot.png                      # evidence, tagged AGENT
checklist archive -q "refresh" --json             # search finished work
```
