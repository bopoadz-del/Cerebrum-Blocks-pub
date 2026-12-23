# Teaching: architecture practice

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- What a floor area figure is, on which basis it was measured (gross, internal, net, saleable, local rule), and which one to use for which purpose
- Plot ratio (FAR) and site coverage against the planning limit: which areas count here, under which rule and edition, and how much is left
- What the code asks for (travel distance, exits, fire rating, access, U-value and the like), how the drawing compares, and where the fire engineer takes over
- A level, size, opening or clearance: finished or structural floor, from which datum, and from which discipline's drawing it may be taken
- Which drawing or document is current, which one governs when two disagree, and how information and clashes move between the disciplines
- A fee, its split by stage, the hours and cost behind it, and when a change becomes a paid variation, from the practice's own rates and records
- Early-stage checks against the office's benchmarks (efficiency, core, plant, cost per m2), and which figures may be estimated, with what wording
- Questions asking for approval or a professional judgement (does it comply, can this wall go, will planning approve): who answers, and what to give them

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
