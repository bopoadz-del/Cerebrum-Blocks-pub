# Teaching: ports and marine terminals

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Berth and channel depth, tide, clearance under the keel, survey age and dredging tolerance
- What a quay, deck, crane rail or paving can carry: outriggers, wheels, stacked cargo, cranes, and whether the capacity is still valid
- Bollard safe working loads, fender energy and reaction, mooring line and weather limits, certificates and damage
- Container stack height by area, wind speeds that stop work or lower the stacks, and which manual revision holds the limit
- Planning a vessel call: is the berth suitable and free, how long the cargo takes, which facts the harbour master needs before berthing
- Which port document to believe, whether a revision or certificate is current, who may accept a figure, and unit and datum mix-ups

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
