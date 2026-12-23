# Teaching: fire protection

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Is a building, area or system protected right now: what is in service, what is impaired, and who may call it adequate
- Hazard classification of a space, and the sprinkler density, design area or gaseous design that follows from it
- Whether the water supply meets the fire system's demand, and whether the flow test behind the figure still counts
- Fire rating of a wall, floor, shaft or door, and what is known about the fire stopping at its penetrations
- Taking a fire system out of service or running with one impaired: valve closure, fire watch, hot work, time limits, decisions
- Commissioning, integrated tests, inspection and maintenance of fire systems: what is proven, overdue or open before occupancy
- Escape provisions, the fire strategy and its assumptions, firefighting access, and which document wins when they conflict

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
