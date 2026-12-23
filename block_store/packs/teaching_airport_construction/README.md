# Teaching: airport construction

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Can a crane, stockpile, plant or works stand here: obstacle surfaces, runway and taxiway safety areas, ILS and other navigation aids, jet blast
- Declared distances, displaced thresholds, NOTAM and AIP notice: is the figure current, who approves a change, is there enough time to notify
- Pavement strength (PCN, ACN, ACR, PCR), thickness and overlay design, subgrade, friction, grades and drainage: what the figure needs and who owns it
- What a night window or closure really gives and costs: effective hours, aborted shifts, airside premiums, rates, rapid-set materials, long lead items
- Choosing and checking a phase: full or partial closure, working beside an open runway, current phasing plan, who may approve what and with what notice
- Running the shift and giving the surface back: access, FOD, airfield lights out of service, handback inspection, runway incursion, wildlife
- Which document to believe when airfield papers disagree, what counts as proof, how to cite it, whether it is current, and unit, datum and bearing mix-ups

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
