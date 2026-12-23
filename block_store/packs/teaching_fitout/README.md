# Teaching: interior fit-out

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- A site dimension or a floor area: surveyed or only drawn, which measuring basis, which revision, and what the base build differs by
- Is there enough power, cooling, water or drainage for the fit-out, based on what is verified and still free today
- How long an item takes from design freeze, approval or order to site, and when it must be ordered at the latest
- Cost of a fit-out package or an area: which rate counts, for which quality band and market, and what makes it out of date
- Fire rating of partitions and doors, fire stopping, and sprinkler and detector cover after the layout changed, before an inspection
- How long fit-out work takes, whether the opening date holds, and the rules for working in an occupied building
- Whose scope an item is, which approvals are still needed and from whom, and which document governs when two disagree
- Snags, defects and incomplete work at the end of a fit-out: what may stay open at completion, who fixes, who pays

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
