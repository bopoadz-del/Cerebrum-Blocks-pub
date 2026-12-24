# The question sheets of September 2026: a record

**These files are a record of September 2026, used by nothing. They are not a script.**

Each `<field>.md` here is the domain owner's own sheet, word for word: what that field
would have to supply before figures could be given, with the marks `[GATE]` (nothing
without it) and `[GAP]` (better with it). There are 15 sheets with 994 questions.
Three fields never had a sheet: data centres, offshore marine and stadiums.

## Why nothing uses them

They were once turned into a `questions.yaml` in each reasoning kit, from which a product
picked its questions. That was the wrong use of them. The owner's word on it: "994
questions thats hardwiring .. my point was to teach the LLM how to ask such questions not
to give him a list of questions to choose from".

So on 24 December 2026 the kits, their question lists, the scripts that made the lists and
the engine that ran the kits were taken out of the Store. The fields are taught instead, in
`block_store/packs/teaching_<field>`: methods in plain steps, which source governs, what must
travel with a figure, what is refused and who decides, with worked cases.

## What this means for a change

- Do not load, parse or generate anything from these files. `tests/blocks/test_kit_interview.py`
  fails if code reads them, or if a list made from them comes back.
- Do not copy questions into a teaching. If a sheet shows that a field's teaching lacks a
  rule or a source, put the method into the teaching in its own words.
- Do not edit the sheets. They say what was asked for then.
