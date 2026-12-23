# Teaching: airline and airport operations

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Maximum take-off and zero-fuel weight, runway performance distances, and the margin of a planned departure against them
- Minimum fuel for a sector, adding up a fuel plan, converting an uplift, tankering, and the fuel price that applies
- Flight duty period and rest limits for a crew, and the hours left against them; whether a crew is legal stays with crew control
- What the minimum equipment list says about a defect, how long its repair interval has left, and who may dispatch with it
- What ground handling and airport services cost at a station: contract or ad hoc rate, out-of-hours uplift, penalties and bonuses
- What a delay costs in each phase, when extra costs start, and how the delay is coded and punctuality counted
- Setting out delay, swap, cancel, divert, ferry and other recovery options with their limits and costs for the duty manager
- Which manual or contract governs, whether it is the current revision, what may be carried or converted, and what to do in a conflict

**No figure of any site is in it.** The numbers in the worked examples are made up to show the method and say so. A figure an answer needs comes from the customer's own files, with its source; where it is missing, the answer says who holds it.

A decision that belongs to a named, competent person stays theirs: the assistant sets out the facts and says who decides.
