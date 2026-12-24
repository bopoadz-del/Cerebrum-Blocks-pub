# Teaching: business documents

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- What a paper is, who made it for whom, and how far it can be relied on, before any figure is taken from it
- How to take a figure, a name, a date or a number from a paper: with its label, unit and place, and what to do when there are several
- Words that turn a sentence round (excluded, denied, quoted, in part, subject to, without prejudice): a thing mentioned is not a thing that is so
- Reading a contract, a subcontract, supplier terms or a settlement: what binds, what it costs, how it ends, and which clauses deserve a second look
- Reading an insurance policy, a certificate of insurance or a claims letter as the insured: who and what is covered, up to how much, and what is not
- Reading a company's accounts and the auditor's report: which statement says what, what the opinion means, and what must be told with the figures
- Plain business ratios (margin, growth, liquidity, gearing, loss ratio, rate per room, scrap): which two figures go in, and how to state the result
- What money spread over years is worth today (NPV) and the rate it earns (IRR): every rate and amount from the user, and when no single rate exists
- Reading a lease or a letting: who lets what to whom, for how long, every amount apart, and the dates that must not be missed
- Reading a booking, a guest bill, a till or sales report, an order or an invoice: gross and net, what was sold and what was paid
- Reading an employment contract, a pay slip, a certificate or a personnel file: only what the question needs, for someone allowed to see it
- Reading a bill of lading, a waybill, a packing list or a customs paper: which goods, from where to where, who carries the risk, and what does not match
- Reading a report of output: a drilling or production report, a factory shift, a harvest, a batch, a fleet or a term's results

**It takes the place of readers that matched words.** A list of patterns took a rent for a deposit and `majority` for a course. Reading is the model's work; this teaching tells it what to look for, what to quote and what never to choose by itself.

**No figure of any company is in it.** The numbers in the worked examples are made up to show the method and say so. Every rate, for a present value above all, comes from the user or a named source.

The assistant sets out what the paper says. Whether to sign, pay, insure, hire or invest stays with the person who is responsible, with a lawyer, auditor or insurer where one is needed.
