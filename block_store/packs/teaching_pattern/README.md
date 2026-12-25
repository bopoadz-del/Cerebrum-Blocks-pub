# Teaching: the pattern for a field that has none

For whoever builds an assistant with the `kernel_harness` block for a field the Store has no teaching for. It shows the shape; the content is the new field's own. `teaching.json` here is a whole, working teaching that belongs to no field.

**This file is copied from, not loaded.** The product loads the teaching written for it:

```python
assistant = Assistant(folder, company)
done = assistant.load_knowledge([("teaching.json", (product / "teaching.json").read_bytes())], publish=True)
assert done["status"] == "ok", done
```

A load is all or nothing: every formula is run on its tests and every worked example is run again.

## What goes in

1. **The user's own way of deciding**, as they told it: which source goes first, what is never guessed, who may say yes, what went wrong once and must not again.
2. **The methods of the work**: the few jobs people will really ask about. One method for one job, not one for each question.
3. **The sums those methods need**, as formulas.

What stays out: the user's figures, limits, prices and names (the assistant reads them from their papers or asks), general knowledge every model has, and lists of questions or words to look for.

## A method

| Part | What it says |
|---|---|
| `name` | the field first, then the job, so that two teachings can live together |
| `purpose` | the job in one line |
| `when_to_use` | the situation, in the words of someone who has it |
| `steps` | how a careful person does it: what is settled first, which source governs, what a figure must carry with it, what ends its use, which sum to call, who decides |
| last steps | one worked case (what was read, what was called, the answer with its sources), and a good answer when something is missing |
| `examples` | the sums of the worked case, for code to run again |
| `source` | where the method comes from, and that the customer's own rules govern |

The sources in square brackets in a worked answer show where a source stands; in a real answer the assistant puts its own source tags there.

Steps explain why, so that the model can handle a case nobody wrote down. They do not say what to answer to a certain wording.

## A formula

One sum, with the unit of each input and of the result, limits only where the thing itself has them (a count is not below zero), two tests or more with different numbers, and its source. What cannot be must fail, not come out as a figure.

## Before it is used

- Every number in a worked case is made up, and the case says so.
- A rule of law, safety or health is not written from memory. The method says which paper it is read from, and that there is no finding without it.
- No method lets the assistant approve, pay, release, prescribe or send. It prepares; a named person decides.
- A test loads the file into the block and asks that nothing was refused.
