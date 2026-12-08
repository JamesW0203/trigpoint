import { describe, expect, it } from "vitest";
import { highlight } from "./highlight";

// highlight() feeds dangerouslySetInnerHTML with repository source: nothing in it may become markup
const markup = (html: string) => html.replace(/<span class="tk-[a-z]+">|<\/span>/g, "");

describe("highlight", () => {
  for (const lang of ["python", "typescript"]) {
    it(`escapes source text (${lang})`, () => {
      const src = `x = "<script>alert('&')</script>" # <img src=x onerror=y>\n</pre><b a="1">&amp;`;
      const out = markup(highlight(src, lang));
      expect(out).not.toMatch(/[<>]/);
      expect(out).not.toMatch(/&(?!amp;|lt;|gt;|quot;)/);
      const back = out.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&amp;/g, "&");
      expect(back).toBe(src);
    });
  }
  it("tags tokens", () => {
    expect(highlight("def f(): return 1", "python")).toContain('<span class="tk-ctl">return</span>');
    expect(highlight("f(x)", "typescript")).toContain('<span class="tk-fn">f</span>');
  });
});
