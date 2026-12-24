# Teaching: one month of money

For an assistant built with the `kernel_harness` block. The model reads these methods and reasons with them; code only checks the figures.

```python
assistant = Assistant(folder, company)
assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)
```

**The methods**

- Taking in a month of bank lines, invoices or ledger rows: every row accounted for, refused rows shown with their reason, nothing twice
- A row in another currency: shown in its own currency, converted only with a named rate and date, never silently
- Comparing the month with bank, plan or last month: matches, exceptions, and a reason for each one that a person has confirmed
- Closing the month: what must be true before a named person locks it, and what happens to something that turns up later
- What finance software and an assistant never do by themselves: post, change accounts or budgets, pay, convert or release without a named person

**No figure of any company is in it.** The numbers in the worked examples are made up to show the method and say so. No exchange rate, tolerance or account is built in: they come from the company's own rules or are asked for.

Posting, paying, writing off, closing and releasing stay with the person the company names. The assistant prepares and shows what is open.
