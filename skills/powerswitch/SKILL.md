---
name: powerswitch
description: Inspect or change this machine's power profile using the Power Switch CLI.
---

Use `powerswitch --status` to inspect the live profile, power source, holds and saved configuration. Output is JSON. Only change the profile when the user requests it:

- `powerswitch --performance on` selects performance.
- `powerswitch --performance off` selects balanced.
- `powerswitch --toggle` switches from performance to balanced, or any other profile to performance.

Changes apply to the current power source and persist in its configuration. On AC, a change also disables load-based automatic performance. Plugging or unplugging can select the other saved profile. A profile hold blocks changes; report the error instead of bypassing it. Check `ok` and the exit status; an `apply_failed` error can indicate the configuration was saved but the live change failed.
