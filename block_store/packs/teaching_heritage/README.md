# Teaching: historic buildings

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Judging a mortar, plaster, stone or other repair material for historic fabric: what evidence is needed, compatibility with the substrate, mix ratios
- What the operative consent covers, its conditions and expiry, repair versus alteration, and what must be referred before work goes on
- What the evidence says about age, phase, original or later fabric, and lost details, without telling a story the sources do not support
- Finding the cause of damp, decay or movement, which investigations must come before a specification, opening up, and what stops work on a find
- Comparing options for a decayed element from monitoring to replacement: necessity, reversibility, cleaning, recording and who decides
- Whether a specification, method statement, survey or analysis still holds after a discovery or change, and which source governs in a conflict
- Estimating duration, repair rates, waiting cost, lead times and the cost of getting heritage work wrong

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
