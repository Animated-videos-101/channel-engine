# channel-engine

Shared jobs for the Animated-videos-101 channels: speech (Deepgram), publishing (Instagram + YouTube via Composio),
metrics and comments. Code only. Each channel's scripts, videos, logs and strategy live in its own private repo;
every job checks that repo out into `./data` (token `HQ_TOKEN`), runs `tools/*.py` against it (`CHANNEL_DIR=data`)
and commits the results back there. Job output goes to `log/runs/` in the private repo, not to these public logs.

- `channels.json`: channel name -> private repo; `enabled` turns on the timed runs for that channel.
- Start a job by hand: `gh api -X POST repos/Animated-videos-101/channel-engine/actions/workflows/<job>.yml/dispatches -f ref=main -f 'inputs[channel]=markaible' ...`
- `publish` checks the connected Instagram/YouTube accounts against the channel's `channel.json` before posting anything.
- Secrets: org secrets `COMPOSIO_API_KEY`, `DEEPGRAM_API_KEY`; repo secret `HQ_TOKEN` (fine-grained, contents read/write on the channel repos only).
  Org variables `S3_BUCKET`, `AWS_ROLE_ARN` (OIDC role; its trust policy must allow this repo).
