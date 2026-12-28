import { Schema } from "@tiptap/pm/model";
import { describe, expect, it } from "vitest";
import { fieldLabelRanges } from "./form-field-utils.js";

const schema = new Schema({
  nodes: {
    doc: { content: "paragraph+" },
    paragraph: { content: "inline*" },
    text: { group: "inline" },
    formField: { group: "inline", inline: true, atom: true },
    hardBreak: { group: "inline", inline: true },
  },
  marks: { bold: {} },
});

const field = () => schema.node("formField");
const text = (value, bold = false) => schema.text(value, bold ? [schema.mark("bold")] : []);
const labels = (...content) => {
  const paragraph = schema.node("paragraph", null, content);
  return fieldLabelRanges(paragraph).map(({ from, to }) => paragraph.textBetween(from, to));
};

describe("fieldLabelRanges", () => {
  it("finds every label after the first, without the gap before it", () => {
    expect(
      labels(
        text("Name: ", true),
        field(),
        text("    "),
        text("Klasse: ", true),
        field(),
        text("\u2003Datum:\u00a0"),
        field(),
      ),
    ).toEqual(["Klasse: ", "Datum:\u00a0"]);
  });

  it("marks only the start of a label that is split by formatting", () => {
    expect(labels(field(), text(" Erster "), text("Host:", true), field())).toEqual(["Erster "]);
  });

  it("leaves fields inside a sentence alone", () => {
    expect(labels(text("Der Host "), field(), text(" liegt im Netz "), field(), text("."))).toEqual([]);
  });

  it("ignores a single field and labels that already start a line", () => {
    expect(labels(text("Name: "), field())).toEqual([]);
    expect(labels(text("Name: "), field(), schema.node("hardBreak"), text("Klasse: "), field())).toEqual([]);
    expect(labels(field(), field())).toEqual([]);
  });
});
