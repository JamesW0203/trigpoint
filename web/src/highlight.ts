// a small tokenizer with VS Code's token colours (no library needed)
const CTL = new Set("if else elif for while do return try catch except finally throw raise switch case break continue await yield import from export default as with pass in of goto".split(" "));
const KW = new Set("const let var function class new typeof instanceof interface type enum extends implements public private protected static readonly async def lambda this self super None True False null undefined true false void delete is not and or get set declare namespace abstract keyof struct int char unsigned long short double float bool auto template typename virtual override".split(" "));
const RE_PY = /(#[^\n]*)|("""[\s\S]*?"""|'''[\s\S]*?'''|[rbfu]?"(?:\\.|[^"\\\n])*"|[rbfu]?'(?:\\.|[^'\\\n])*')|(\b\d[\d_.]*\b)|([A-Za-z_]\w*)|(@\w+)/g;
const RE_C = /(\/\/[^\n]*|\/\*[\s\S]*?\*\/)|("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|(\b\d[\d_.]*\b)|([A-Za-z_$][\w$]*)|(@\w+|#\s*\w+)/g;
const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);
/** Colour code as HTML. `links` turns the names that start at these offsets of `text` into links:
 * the value is the link's index, put on the token as `data-link`, with `title` as its tooltip; an
 * AI-made link is marked `tk-ai`. */
export function highlight(text: string, lang: string, links?: Map<number, { index: number; title: string; ai?: boolean }>) {
  const re = lang === "python" ? RE_PY : RE_C;
  re.lastIndex = 0;
  let out = "";
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text))) {
    out += esc(text.slice(last, m.index));
    last = re.lastIndex;
    const t = esc(m[0]);
    if (m[1]) out += `<span class="tk-com">${t}</span>`;
    else if (m[2]) out += `<span class="tk-str">${t}</span>`;
    else if (m[3]) out += `<span class="tk-num">${t}</span>`;
    else if (m[5]) out += `<span class="tk-meta">${t}</span>`;
    else {
      const w = m[4];
      const call = /^\s*\(/.test(text.slice(last, last + 40));
      const cls = CTL.has(w) ? "tk-ctl" : KW.has(w) ? "tk-kw" : call ? "tk-fn" : /^[A-Z]/.test(w) ? "tk-type" : "tk-var";
      const link = links?.get(m.index);
      out += link
        ? `<span class="${cls} tk-link${link.ai ? " tk-ai" : ""}" data-link="${link.index}" title="${esc(link.title)}">${t}</span>`
        : `<span class="${cls}">${t}</span>`;
    }
  }
  return out + esc(text.slice(last));
}
