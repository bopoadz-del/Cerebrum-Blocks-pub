# Teaching: pumping stations

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Quote a rated figure, limit or curve value for one pump or station: which document proves it, what must travel with it, whether it is still current
- Judge whether a pump has enough suction head (NPSH) in the worst case, or why it cavitates; also submergence and air drawing
- Where a pump may run on its curve: preferred and allowable flow range, minimum flow, speed changes, pumps in parallel, and 'can we run it harder'
- Check pressure in the discharge and rising main: surge study still valid, surge and discharge limits, 'will the main take it'
- A pump or station is in trouble: trip setpoints, alarms, bypassed protection, reset and restart, options open and who decides
- Wet well questions: working volume, starts per hour, time to overflow, retention and septicity, silting
- What pumping costs: energy per m3, efficiency loss, off-peak shifting, overhaul, spares and lead time, cost of a station down
- Work safely at a station: wet well or chamber entry, H2S, lock-off before mechanical work, pump lifting, emergencies

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
