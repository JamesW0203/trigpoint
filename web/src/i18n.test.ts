import { describe, expect, it } from "vitest";
import { getLang, setLang, t } from "./i18n";

describe("i18n", () => {
  it("speaks Chinese by default and switches", () => {
    expect(getLang()).toBe("zh");
    expect(t("目录", "Folders")).toBe("目录");
    setLang("en");
    expect(t("目录", "Folders")).toBe("Folders");
    setLang("zh");
    expect(t("目录", "Folders")).toBe("目录");
  });
});
