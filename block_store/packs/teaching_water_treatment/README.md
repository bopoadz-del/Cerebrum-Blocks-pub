# Teaching: water treatment

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Whether disinfection is enough: CT required for the day's water against CT achieved, by segment, and log inactivation
- The contact time of a tank: theoretical, T10 or tracer study, at which flow and level, and whether the study still applies
- Chemical doses: as product or as active, at the delivered strength, what sets the dose, its permitted maximum, and pump settings
- The limit that applies to turbidity, chlorine residual or another parameter, and whether a reading is within it
- Filter loading, backwash, filter-to-waste, clarifier loading and membrane flux: working them out and judging them by plant limits
- Raw water trouble, a failed unit, 'is it safe to supply', a boil notice or a shutdown: options, storage hours, cost, and who decides
- Chlorine rooms, confined spaces, chemical storage, spills and gas release: what the site's papers say and who permits entry
- Which document governs, whether it is still valid, what may be derived or carried over, and how to report a conflict or a gap

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
