# Teaching: oil and gas construction

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Pressure questions and test packs: which pressure is meant, hydrostatic or pneumatic test, lowest-rated component, what to isolate, exclusion radius
- Hot work, vessel entry, opening a line: live gas test, isolation certificate, permits, simultaneous operations and shift handover
- Hazardous zones, temporary equipment in the plot, Ex certificates, gas detection, earthing, spacing, fireproofing, blast rating, bunding and drainage
- Welding procedure cover, welder continuity, preheat and post-weld heat treatment, NDT extent and acceptance, repairs, material identity
- Planning work in a live plant or turnaround: real tool time, permit delays, tie-in options, hard limits, cost of overrun, rates and long lead items
- Mechanical completion, punch lists, handover, nitrogen purge, pre-start-up review and readiness for hydrocarbons
- Which document governs when code, specification, P&ID and datasheet disagree, whether an approved change has reached it, how to cite, unit mix-ups

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
