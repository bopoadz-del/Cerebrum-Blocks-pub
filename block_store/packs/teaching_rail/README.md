# Teaching: railway and metro construction

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Which twist, cant, cant deficiency, gauge or alignment limit applies, whether a measurement passes it, and which document governs when they disagree
- Whether a stress-free temperature record can be relied on, and what is known about stressing, buckling risk and rail temperature working limits
- Which temporary speed restriction or handback speed applies after works, what lifts it, what ballast records show, and what must be true before handback
- Whether a structure, platform, plant or temporary works fits the clearance envelope, and what makes a clearance figure usable
- Face pressure at a chainage, over-excavation, grouting, and settlement triggers for buildings and assets above a tunnel or excavation
- What is in possession, protected or restricted right now, how fresh that knowledge is, and who decides go or no-go on the track
- Isolation and proving dead, bonding, electrical clearances, signal sighting, interference and the systems tests needed before handback
- How much of a possession is really productive, what access and disruption cost, lead times, and which access options are possible

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
