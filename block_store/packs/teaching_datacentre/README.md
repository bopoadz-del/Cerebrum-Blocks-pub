# Teaching: data centres

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Whether a system or a failure was tested, at what level and load, and how far that test result can be relied on today
- What redundancy the facility has: as designed, as built, or as it is running now (N, N+1, 2N, Tier, maintainability)
- Whether the facility rides through a cooling or power failure, for how many minutes, and what evidence proves it
- How much power or cooling is really available for new racks once redundancy is held back and the present load is counted
- Working out or judging a PUE figure: which kind it is, at what load and outside temperature, and whether it can be right
- How long the UPS batteries and the generators carry the load, at the real load rather than the nameplate
- Requests to go live, accept IT load, energise, take a power string down or skip a test: the facts to set out and who decides
- Choosing between documents, checking a figure belongs to this facility and is current, and what to say when data is absent

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
