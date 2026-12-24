# Teaching: cosmetic and aesthetic clinics

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Units of a neuromodulator: whose units they are, reconstitution and concentration, area, session limit, and why brands are never converted
- Dermal fillers: product and class, whether it can be reversed, volume per area and per session, and what was injected before
- Hyaluronidase: elective or for a blocked vessel, which protocol version, which product it works on, and whether stock and storage are right now
- Laser, light and other energy devices: fluence, pulse, cooling and passes for one device, skin type and area, test patches and servicing
- Peels and topical products by active, strength, pH and contact time, and the maximum amount of a numbing agent in mg
- Screening before treatment, the contraindication list, who signs, treatment intervals, and the questions only a practitioner answers
- Being ready for a complication and following it up: where the protocols are, who is on call, what is held, and how the event is recorded
- Which document governs a figure, whether a protocol is current, what may never be converted or carried over, and what to do when sources differ
- Prices, product cost, chair time, packages and what a complication costs, from the clinic's own records

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so; none is a dose or a setting for anybody. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
