# Teaching: stadiums and venues

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- How many people an event, stand or venue may hold and whether the stewards on duty match it, from the safety certificate and the stands really open
- How long people take to get in or out, and what the exits, passageways and turnstiles can pass with the doors, gates and turnstiles that work right now
- What the pitch readings say (hardness, moisture, infill, pile height, drainage, grow-in), whether they still count, and how they sit against both limits
- Whether measured pitch lighting (horizontal and vertical lux, uniformity, colour index) meets the class of the competition being broadcast, and if the test still holds
- What a rigging point, roof, stand, barrier or pitch overlay can carry against the load planned, from its own certificate or assessment
- What is really working on the day (cameras, PA, scoreboard, doors, turnstiles, roof, automatic systems) and which answers cannot be given until that is known
- Whether a figure from another layout, event, phase, venue or tour stop may be used here, and how to get the right one when it may not
- Go/no-go questions on event, pitch, stand, capacity, rigging, lights, roof, turnstile, stewards or tour: who decides, and the facts to hand them

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
