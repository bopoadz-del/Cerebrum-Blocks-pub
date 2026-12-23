# Teaching: oil and gas operations

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Quote a pressure, relief setting or design limit for a tag: which pressure it is, gauge or absolute, which level, and which document proves it
- Where the plant is against alarm, trip and safe operating limit; what to do in a problem; 'can we keep running'; who may authorise it
- Trips, emergency shutdown, relief valves, detectors: setting, whether in service now, test due, override rules, 'can we bypass this trip'
- Prepare a permit or judge its state: isolations proved, breaking containment, hot work, confined space, work that clashes, shift handover
- Wall loss and corrosion rate at a measuring point, what may be said of remaining life, inspection due or overdue, extending an interval
- Read gas and flow figures rightly: %LEL, %vol or ppm; H2S, benzene and CO limits with their averaging time; standard, normal or actual flow
- Can this diagram, procedure, study or certificate be relied on: revision, approved changes since, and what to do when two sources disagree
- What an outage, rate cut, turnaround, overrun or consumable costs: deferment per hour, steps, restart cost, long-lead stock

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
