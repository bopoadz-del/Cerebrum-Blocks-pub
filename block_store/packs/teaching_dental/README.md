# Teaching: dental clinics

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Which maximum dose of a local anaesthetic applies: the source that governs, its edition, the conditions it holds for, and two sources that differ
- From a maximum per kilogram to mg and cartridges, with every step shown: weight, strength, volume, rounding, and several agents in one session
- The emergency kit: what is held, each dose with its source, expiry and checks, who is trained, and where the protocol stands
- Exposure settings of an x-ray unit, who justifies an exposure, recall for routine images, and quality checks
- Autoclave cycles and their validation, releasing a load, tracing instruments to a patient, and the waterline regime
- Insertion and screw torque, drill speed and sequence, healing time and safety margins for an implant, each within one implant system
- Medical history before treatment, what the practice's rules ask for with a condition or a medicine, and the questions only a clinician answers
- Which document governs a clinical figure, whether a protocol is current, what may not be derived, and what to do when two sources differ
- Fees, chair time, laboratory and material cost, recall intervals and remakes, from the practice's own records

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so; none is a dose or a setting for anybody. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
