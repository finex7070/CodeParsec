---
name: sessions
description: Find earlier sessions on this machine ("how did we …", "continue where we left off"): `codeparsec sessions search|last|show`.
---

# Sessions

Local transcripts only.

```bash
codeparsec sessions search "Addressables Build"
codeparsec sessions show 3f2a9c1b --around "Addressables"
codeparsec sessions last
```

- `search "<terms>"`: ID, date, topic, excerpt. This project; `--all-projects`, `--since <date>`.
- `show <ID>`: section of the session. `--around "<term>"`, `--tail`; cut output gives the continue command.
- `last`: recent sessions of this project.
- Several terms or IDs per call.

Prompt-time session hints are pointers, not tasks. Lasting facts: `codeparsec memory add`.
