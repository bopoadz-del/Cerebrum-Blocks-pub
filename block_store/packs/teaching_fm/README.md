# Teaching: facilities management

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Where a statutory or required maintenance item stands (test, inspection, certificate), which regime demands it, whether it is overdue, and who may defer it
- Facts that must never be guessed (asbestos, isolation points, fire system status, load limits, access limits): where the answer lives and who confirms it
- Whether a system or its standby is really available at this moment, from the building management system and the manual log together, not from the register
- Whether a job met its response or repair time, with the clock started and stopped as the contract defines it and the pauses it allows
- What the asset register says about an asset, how far it can be trusted, and what to verify in the building before relying on it
- Whether a failure is a defect, a warranty matter, a maintenance failure or wear; who pays and does the work; what was missing at handover
- Running cost per m2, the balance of reactive and planned work, and what deferring maintenance really costs, from this site's records
- What to do when important plant fails: compare repair, standby, hire, replace, defer or close the space, with what rules each out and who authorises it

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
