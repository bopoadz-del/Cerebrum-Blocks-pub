"""Whose a lead time is, and which time is one. Every answer here is worked out by hand from the sentence: weeks times seven."""
import asyncio

import pytest

from app.blocks.document_engine.lead_times import LeadTimeReader
from app.blocks.document_engine_block import DocumentEngineBlock

READER = LeadTimeReader(["generator", "chiller", "switchgear", "transformer", "UPS", "CRAH", "CDU"])
g, c, t, s, u = "generator", "chiller", "transformer", "switchgear", "ups"

SENTENCES = [
("Generator: warranty 730 days, lead time 20 weeks.",{g:140}),
("22 weeks for generators, 18 weeks for chillers.",{}),
("Lead time: 22 weeks for generators, 18 weeks for chillers.",{g:154,c:126}),
("Lead times are 22 weeks for generators and 18 weeks for chillers.",{g:154,c:126}),
("Lead times: generator 22 weeks, chiller 18 weeks.",{g:154,c:126}),
("The generator shall be commissioned within 14 days of delivery; its lead time is 20 weeks.",{g:140}),
("The generator shall be commissioned within 14 days of delivery. Its lead time is 20 weeks.",{g:140}),
("The generator fuel tank shall hold fuel for 3 days of operation.",{}),
("Generator price is payable within 30 days.",{}),
("Chiller filters are changed every 90 days.",{}),
("Transformer oil test takes 2 days. Transformer lead time 30 weeks.",{t:210}),
("The generator has a lead time of 20 weeks and a load test of 3 days.",{g:140}),
("The generator has a load test of 3 days and a lead time of 20 weeks.",{g:140}),
("The generator runs a load test of 3 days after a lead time of 20 weeks.",{}),
("Generator and chiller lead time: 20 weeks.",{g:140,c:140}),
("The generator and the chiller have a lead time of 20 weeks.",{g:140,c:140}),
("Lead time 20 weeks for the generator.",{g:140}),
("A 20-week lead time applies to the generator.",{g:140}),
("The 20-week generator lead time applies.",{g:140}),
("The generator has a 20-week lead time.",{g:140}),
("The lead time of the generator is 20 weeks.",{g:140}),
("The lead time for the generator is 20 weeks, for the chiller 18 weeks.",{g:140,c:126}),
("Generator lead time 12.5 weeks.",{g:87.5}),("Generators lead time 1,200 days.",{g:1200}),
("Generator lead time 8 to 10 weeks.",{g:70}),("Generator lead time 8-10 weeks",{g:70}),
("Generator lead time 20 weeks and transformer lead time 30 weeks.",{g:140,t:210}),
("Generator lead time 22 weeks, chiller 18 weeks.",{g:154,c:126}),
("Generator lead time 22 weeks, chiller 365 days warranty.",{g:154}),
("Generator lead time 5 months.",{}),("Chiller lead time 60 working days.",{}),
("Generator lead time 120 calendar days.",{g:120}),
("LV switchgears: lead time is sixteen weeks",{}),
("Generator 2,500 kVA, lead time 16 weeks.",{g:112}),
("Generator (2 No.) lead time 22 weeks from order",{g:154}),
("Generator 1: lead time 22 weeks. Generator 2: lead time 24 weeks.",{g:[154,168]}),
("Generator fuel pump lead time 5 weeks.",{}),
("Generator fuel tank: lead time 5 weeks.",{}),
("The pump has a lead time of 20 weeks; the generator is on site.",{}),
("The generator is on site; the pump has a lead time of 20 weeks.",{}),
("The generator is on site and the pump is ordered; its lead time is 20 weeks.",{}),
("The generator feeds the pump; its lead time is 5 weeks.",{}),
("Generator on site, pump ordered, lead time 20 weeks.",{}),
("Generator on site. Pump: lead time 20 weeks.",{}),
("The pump feeds the chiller with a lead time of 5 weeks.",{}),
("Pump feeds chiller and has a lead time of 5 weeks.",{}),
("The spare parts for the generator have a lead time of 4 weeks.",{}),
("Lead time for generator spare parts is 4 weeks.",{}),
("Lead time for the pump is 5 weeks, generator warranty 730 days.",{}),
("Generator lead time is 4 weeks longer than the chiller lead time of 20 weeks.",{}),
("Generator lead time 20 weeks plus 2 weeks shipping.",{}),
("Generator lead time 20 weeks or 26 weeks.",{}),
("Generator lead time 20 weeks (140 days).",{g:140}),
("Generator lead time 20 weeks / 140 days.",{g:140}),
("Generator lead time 20 weeks, 30 days payment.",{g:140}),
("Generator (lead time 20 weeks), chiller (lead time 60 days)",{g:140,c:60}),
("Generator (22 weeks lead time)",{g:154}),
("Generator warranty 365 days lead time 60 days",{}),
("Generator: warranty 2 years, payment 30 days, delivery 14 days, lead time: 20 weeks ex works.",{g:140}),
("Long lead time items: generator, chiller and switchgear, 26 weeks each.",{}),
("Generator lead time is not to exceed 20 weeks.",{g:140}),
("Generator lead time is no longer 20 weeks.",{}),
("Is the generator lead time 20 weeks?",{}),
("Generator installation lead time 2 weeks.",{}),
("Generator: shipping lead time 3 weeks, total lead time 20 weeks.",{g:140}),
("Generator\nLead time: 20 weeks\nWarranty: 730 days",{g:140}),
("Generator\nWarranty: 730 days\nLead time: 20 weeks",{}),
("Lead times\nGenerator: 22 weeks\nChiller: 18 weeks\nWarranty\nChiller: 365 days",{g:154,c:126}),
("Equipment | Warranty | Lead time\nChiller | 365 days | 60 days\nGenerator | 2 years | 22 weeks",{c:60,g:154}),
("| Equipment | Lead time (weeks) |\n|---|---|\n| Generator | 22 |",{g:154}),
("Generator | 22 weeks",{}),("Generator | Lead time 22 weeks",{g:154}),
("Lead time: generator 22 weeks, pump 3 weeks, chiller 18 weeks",{g:154}),
("The generators (2 MVA each) have a lead time of approx. 20 weeks.",{g:140}),
("Supply and install generator, lead time 20 weeks",{g:140}),
("The chiller: capacity 500 TR; lead time 10 weeks; warranty 24 months",{c:70}),
("The transformer was delivered in 30 days. The pump lead time is 20 weeks.",{}),
("Approval lead time for the generator is 3 weeks.",{}),
("Generator approval: 2 weeks lead time",{}),
("Generator needs 3 days of testing and 20 weeks lead time",{}),
("The lead time of the generator is\n20 weeks.",{g:140}),("Generator lead time 20\nweeks",{g:140}),("Warranty\nLead time\n730 days\n140 days",{}),
("Generator needs 3 days of testing, lead time 20 weeks",{g:140}),
("The lead time is 20 weeks for the generator and 30 weeks for the transformer.",{g:140,t:210}),
("The lead time is 20 weeks for the pump and 30 weeks for the transformer.",{}),
("Transformer: lead time 30 weeks; warranty 5 years; delivery within 10 days of notice.",{t:210}),
("Generator warranty 730 days; lead time 20 weeks.",{g:140}),
("Generator warranty 730 days, lead time 20 weeks.",{g:140}),
("Generator warranty 730 days, capacity 2 MVA, lead time 20 weeks.",{g:140}),
("The chiller's warranty is 2 years; its lead time is 20 weeks.",{c:140}),
("Generator 2 MVA, warranty 24 months, delivery 14 days, lead time 20 weeks.",{g:140}),
("Generator warranty 730 days, pump 5 kW, lead time 20 weeks.",{}),
("Generator fuel tank 500 l, lead time 20 weeks.",{}),
("Lead time from order to delivery of the generator: 20 weeks",{}),
("Switchgear lead-time 24 wks; UPS lead-time 45 days",{s:168,u:45}),
("SWITCHGEAR ROOM LEAD TIME 24 WEEKS",{}),
("Chillers are guaranteed for 2 years with a lead time of 20 weeks.",{}),
("The generator, which has a lead time of 30 weeks, is on the list.",{g:210}),
("UPS 500 kVA lead time 140 days",{u:140}),("UPS-1 lead time 140 days",{u:140}),
("UPS batteries lead time 40 days",{}),
("The contractor shall order a generator with a lead time of 20 weeks.",{g:140}),
("Generator: 22 weeks lead time.",{g:154}),
("The generator's lead time is 20 weeks.",{g:140}),("Generators' lead time: approx. 20 weeks",{g:140}),
("The generator has a lead\ntime of 20 weeks.",{g:140}),
("Generator – 2 MVA diesel, lead time 20 weeks",{g:140}),
("Generator lead time was 26 weeks, now 20 weeks",{}),
("Transformers (lead time: 30 weeks) and chillers (lead time: 12 weeks) are long-lead.",{t:210,c:84}),
("Generators carry a two-year warranty and a 20 week lead time.",{g:140}),("Lead time of 20 weeks applies to generators; chillers take 12 weeks.",{g:140}),
("The warranty of the generator is 730 days and the lead time is 20 weeks.",{}),("Lead time: 20 weeks.",{}),("Transformerless UPS lead time 10 weeks",{u:70}),
("The generator is on the roof. The lead time is 20 weeks.",{g:140}),
("The generator is on the roof. The pump is new. The lead time is 20 weeks.",{}),
("Chiller and pump lead time 20 weeks",{}),
("Pump lead time 3 weeks, generator lead time 20 weeks",{g:140}),
("Generator lead time in weeks: 20",{}),
("If the generator lead time is 20 weeks, order in May.",{}),
("The generator has a lead time of 20 weeks from order and a warranty of 24 months.",{g:140}),
("Generator warranty: 730 days. Lead time: 20 weeks.",{}),
("The generator is guaranteed for 24 months and has a lead time of 20 weeks.",{g:140}),
("Delivery: generator 5 days. Chiller lead time 10 weeks.",{c:70}),
("The generator, chiller and transformer have lead times of 20, 18 and 30 weeks respectively.",{}),
("Generators have a lead time of 20 weeks, chillers of 18 weeks and transformers 30 weeks.",{g:140,c:126,t:210}),
]

TABLES = [
([["Equipment","Warranty","Lead time"],["Generator","24 months","22 weeks"],["Chiller","365 days","60 days"]],{g:154,c:60}),
([["No","Item","Supplier","Qty","Lead time"],["1","Transformer 2 MVA","Acme","2","36 weeks"],["2","UPS 500 kVA","Beta","4","140 days"]],{t:252,u:140}),
([["Equipment","Lead time (weeks)"],["Generator","22"],["Chiller","16-18"]],{g:154,c:126}),
([["Equipment","Lead time"],["Generator","22"]],{}),
([["Equipment","Lead time (months)"],["Generator","5"]],{}),
([["Equipment","Lead time"],["Generator","TBC"],["Chiller",""]],{}),
([["Equipment","Lead time min","Lead time max"],["Generator","20 weeks","26 weeks"]],{}),
([["Equipment","Component","Lead time"],["Generator","Alternator","26 weeks"]],{}),
([["Item","Lead time"],["Generator fuel tank","5 days"],["Spare parts for generator","4 days"],["Chillers for block A","10 weeks"]],{c:70}),
([["","Generator","Chiller"],["Warranty","365 days","730 days"],["Lead time","22 weeks","60 days"]],{g:154,c:60}),
([["Long lead list",""],["Equipment","Delivery lead time, wks"],["LV Switchgear","20"]],{s:140}),
([["Equipment","Warranty"],["Chiller","365 days"]],{}),
([["Equipment","Remarks"],["Chiller","Lead time 10 weeks, warranty 365 days"]],{c:70}),
([["Equipment","Shipping lead time","Lead time"],["Chiller","3 weeks","20 weeks"]],{c:140}),
([["Lead time","Equipment"],["20 weeks","Chiller"]],{c:140}),
([["Pump","Lead time"],["Pump P1","20 weeks"]],{}),
]

# A heading "Lead time" holds for its own table alone: rows, the lead times in them, what is given back to be judged.
E, W, G, C = ["Equipment", "Lead time"], ["Equipment", "Warranty"], ["Generator", "22 weeks"], ["Chiller", "365 days"]
N = ["", ""]
STACKED = [
    ([E, G, N, W, C], {g: 154}, []),
    ([E, G, W, C], {g: 154}, []),
    ([E, G, ["Equipment", "Warranty (months)"], ["Chiller", "24"]], {g: 154}, []),
    ([["Equipment", "Lead time (weeks)"], ["Generator", "22"], ["Plant", "Warranty (months)"], ["Chiller", "24"]], {g: 154}, []),
    ([E, G, ["Equipment", "Warranty 2 years"], C], {g: 154}, []),
    ([E, G, ["Plant", "Payment days"], ["Chiller", "45 days"]], {g: 154}, []),
    ([E, G, ["Plant", "Buffer"], ["Chiller", "3 days"]], {g: 154}, ["Chiller | 3 days"]),
    ([E, G, N, C], {g: 154}, ["Chiller | 365 days"]),
    ([E, G, ["Warranties", ""], C], {g: 154}, ["Chiller | 365 days"]),
    ([E, G, ["Payment terms", "Payment terms"], ["Chiller", "45 days"], ["UPS", "30 days"]], {g: 154}, ["Chiller | 45 days", "UPS | 30 days"]),
    ([["Long lead items", "", ""], ["Equipment", "Supplier", "Lead time"], ["Transformer", "Acme", "30 weeks"], ["Payment", "", ""],
      ["Equipment", "Supplier", "Payment"], ["Chiller", "Beta", "45 days"], ["UPS", "Beta", "30 days"]], {t: 210}, []),
    ([E, G, N, ["Chiller warranty", ""], C, N, E, ["UPS", "10 weeks"]], {g: 154, u: 70}, ["Chiller | 365 days"]),
    ([W, C, N, E, G], {g: 154}, []),
    # what stays one table
    ([E, N, G, ["Pump", "TBC"], ["Fan", "ex stock"], ["Chiller", "10 weeks"]], {g: 154, c: 70}, []),
    ([E, N, G, N, ["Chiller", "10 weeks"], N, ["UPS", "9 weeks"]], {g: 154, c: 70, u: 63}, []),
    ([E, ["Electrical", ""], G, ["Mechanical", ""], ["Chiller", "10 weeks"], ["Warranties", ""], ["UPS", "365 days"]], {g: 154, c: 70}, ["UPS | 365 days"]),
    ([E, ["", "(weeks)"], ["Generator", "22"], ["Chiller", "20 weeks after approval"]], {g: 154, c: 140}, []),
    ([["No", "Item", "In stock", "Lead time"], ["1", "Pump", "No", "TBC"], ["2", "Chiller", "No", "10 weeks"]], {c: 70}, []),
    ([E, G, E, ["Chiller", "10 weeks"]], {g: 154, c: 70}, []),
]


def told(found):
    days = {}
    for equipment, value, *_ in found.read:
        if value not in days.setdefault(equipment, []):
            days[equipment].append(value)
    return {equipment: values[0] if len(values) == 1 else values for equipment, values in days.items()}


@pytest.mark.parametrize("text,wants", SENTENCES)
def test_a_lead_time_is_the_one_the_sentence_calls_so_and_of_whom_it_names(text, wants):
    found = READER.read([text], [])
    assert told(found) == wants
    if not wants and "lead time" in text.lower() and "\n" not in text:
        assert found.not_placed  # and what could not be placed is given back


@pytest.mark.parametrize("rows,wants", TABLES)
def test_a_lead_time_in_a_table_is_the_one_of_its_column(rows, wants):
    assert told(READER.read([], [rows])) == wants
    assert told(READER.read(["\n".join("\t".join(row) for row in rows)], [])) == wants


@pytest.mark.parametrize("rows,wants,given_back", STACKED)
def test_a_heading_holds_for_its_own_table_alone(rows, wants, given_back):
    found = READER.read([], [rows])
    assert told(found) == wants and found.not_placed == given_back
    for sign in ("\t", " | "):  # the same in a text: there a line without a sign ends the table as an empty one does
        found = READER.read(["\n".join(sign.join(row) if any(row) else "" for row in rows)], [])
        assert set(told(found).items()) <= set(wants.items())


def test_the_list_under_lead_times_ends_with_an_empty_line():
    found = READER.read(["Lead times\nGenerator: 22 weeks\n\nChiller: 365 days\nUPS: 30 days"], [])
    assert told(found) == {g: 154} and found.not_placed == ["Chiller: 365 days", "UPS: 30 days"]
    found = READER.read(["Lead times\n\nGenerator: 22 weeks\n\nChiller: 10 weeks\n\nWarranty\n\nUPS: 365 days"], [])
    assert told(found) == {g: 154, c: 70}  # written with an empty line after every one


def test_a_word_file_and_a_sheet_with_two_tables(tmp_path, monkeypatch):
    docx, openpyxl = pytest.importorskip("docx"), pytest.importorskip("openpyxl")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    for between in ([""], ["", ""], ["Warranties"]):
        paper = docx.Document()
        for rows in ([E, G], [W, C]):
            table = paper.add_table(0, 2)
            for row in rows:
                for cell, words in zip(table.add_row().cells, row):
                    cell.text = words
            for words in between:
                paper.add_paragraph(words)
        paper.save(tmp_path / "two.docx")
        assert bought(file_path="two.docx")[1] == {"generator": 154}
    book = openpyxl.Workbook()
    for row in (E, G, [], W, C):
        book.active.append(row)
    book.save(tmp_path / "two.xlsx")
    out, plan = bought(file_path="two.xlsx")
    assert plan == {"generator": 154}
    assert "365 days" in next(spec for spec in out["equipment_specs"] if spec["equipment"] == "Chiller")["not_read"]


def bought(**said):
    out = asyncio.run(DocumentEngineBlock().execute(said, {}))["result"]
    return out, {a["activity_name"].removeprefix("Procure ").lower(): a["duration"] for a in out["downstream"]["schedule_engine"]["procurement_activities"]}


def test_what_cannot_be_told_goes_into_no_schedule_and_is_named():
    out, plan = bought(text="The chiller arrives in 10 weeks. The pump and the generator: lead time to be agreed, 20 weeks at most. Transformer lead time 30 weeks.")
    assert plan == {"transformer": 210}
    specs = {spec["equipment"].lower(): spec for spec in out["equipment_specs"]}
    assert "10 weeks" in specs["chiller"]["not_read"] and "source" not in specs["transformer"]
    assert out["lead_times_not_placed"] == ["The pump and the generator: lead time to be agreed, 20 weeks at most."]


def test_the_table_of_a_pdf_keeps_its_columns(tmp_path, monkeypatch):
    fitz = pytest.importorskip("fitz")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    paper = fitz.open()
    page = paper.new_page()
    rows = [("Equipment", "Warranty", "Lead time"), ("Chiller", "365 days", "60 days"), ("Generator", "730 days", "22 weeks")]
    for i in range(4):
        page.draw_line((60, 80 + 30 * i), (420, 80 + 30 * i))
        page.draw_line((60 + 120 * i, 80), (60 + 120 * i, 170))
    for y, row in enumerate(rows):
        for x, cell in enumerate(row):
            page.insert_text((66 + 120 * x, 100 + 30 * y), cell)
    paper.save(tmp_path / "list.pdf")
    paper.close()
    assert bought(file_path="list.pdf")[1] == {"chiller": 60, "generator": 154}
