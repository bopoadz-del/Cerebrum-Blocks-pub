# Teaching: offshore marine works

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Quote any limit for a lay, reel or lift spread: what must travel with it, which document proves it, whether it still holds and what may not be carried over
- Is the pipe or cable within its lay tension, strain or stress limits: the allowed band, units, static or dynamic, which region, tensioner capacity
- Settings that shape the pipe: stinger radius and rollers as actually set, minimum bend radius, spooling, straightener and residual curvature
- Can the vessel hold position: DP capability after a failure, present state of thrusters, generators and references, footprint, drive-off time
- Compare a forecast with an operation's weather limits: wave height, period and direction together, forecast allowance, duration plus contingency
- Check a crane lift: capacity for this boom, radius and mode, dynamic and skew factors, rigging, sea state for the lift class
- Someone asks may we start, continue, go closer, dive or run on fewer thrusters: gather the facts and name the person who decides
- What waiting or delay costs a marine spread: day rate, spread multipliers, how to show it without pushing a decision

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
