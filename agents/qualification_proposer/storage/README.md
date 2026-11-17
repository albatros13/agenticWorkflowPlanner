Private immutable proposal and conversation runs. Runtime files are ignored by Git.
Configure with QUALIFICATION_RUNS_DIR or config/storage.json.

Conversation revisions store `conversation.json` with the full transcript, accumulated
decisions, deferrals, parent revision and input fingerprint. Review revisions also store
the existing `proposal.json` and `rules.qr`. Projects keep only a reference and status;
neither resuming nor accepting rewrites a saved revision. Old proposal runs need no migration.
