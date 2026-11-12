Private immutable eFLINT property proposals live in `runs/<id>/proposal.json` and
`runs/<id>/properties.ltl`. Runtime files are ignored by Git. The coordinator copies
accepted LTL into shared project storage; agents do not read one another's private files.
