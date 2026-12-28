// Labelled fill-in fields that share a line, like "Name: [ ]   Klasse: [ ]": returns where each label
// after the first starts, as { from, to } offsets into the block's content. Narrow screens begin a new
// line there. A label ends with a colon; fields inside a sentence have none and stay in the sentence.
export function fieldLabelRanges(block) {
  const ranges = [];
  let afterField = false;
  let texts = [];
  block.forEach((child, offset) => {
    if (child.isText) {
      texts.push({ text: child.text, offset });
      return;
    }
    if (child.type.name === "formField") {
      const label = texts.map((part) => part.text).join("");
      const first = texts.find((part) => part.text.trim());
      if (afterField && first && label.trimEnd().endsWith(":")) {
        const indent = first.text.length - first.text.trimStart().length;
        ranges.push({ from: first.offset + indent, to: first.offset + first.text.length });
      }
      afterField = true;
    } else if (child.type.name === "hardBreak") {
      afterField = false;
    }
    texts = [];
  });
  return ranges;
}
