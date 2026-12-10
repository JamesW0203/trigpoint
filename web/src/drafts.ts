/** The code editor's unsaved edits, kept outside the cards: a card scrolled off screen or
 * deselected is unmounted, and its edit must still be there when it comes back. */

export class Drafts {
  /** unsaved text by block id, and the block's code it was written on */
  private text = new Map<string, { text: string; base: string }>();
  /** saved, waiting for the re-indexed map: the index the save produced, by block id */
  private landing = new Map<string, number>();

  /** What the card shows: its edit, or its code. A draft equal to the code is no edit. */
  shown(id: string, original: string | null): string | null {
    if (original === null) return null;
    const d = this.text.get(id);
    return d !== undefined && d.text !== original ? d.text : original;
  }

  edit(id: string, v: string, original: string) {
    if (v === original) this.text.delete(id);
    else this.text.set(id, { text: v, base: this.text.get(id)?.base ?? original });
  }

  /** The code under the edit changed (the map reloaded after a change made elsewhere): saving now
   * would overwrite that change, so the card says so first. Not for the card's own save landing. */
  stale(id: string, original: string | null): boolean {
    const d = this.text.get(id);
    return !!d && original !== null && d.text !== original && d.base !== original && !this.landing.has(id);
  }

  /** Throw the edit away: the card shows the code as it is in the file. */
  discard(id: string) {
    this.text.delete(id);
  }

  /** Saved: until the card has code from index `indexedAt` it keeps showing the edit, so it does
   * not flash back to the old code. */
  saved(id: string, indexedAt: number) {
    this.landing.set(id, indexedAt);
  }

  isLanding(id: string) {
    return this.landing.has(id);
  }

  /** The card has code from index `textAt`: once that is the saved one (or later), the edit is in
   * the file and is dropped, whether or not the block's own lines changed (a save that only added
   * blank lines after a function leaves its lines as they were). Returns whether it dropped one. */
  arrived(id: string, textAt: number): boolean {
    const at = this.landing.get(id);
    if (at === undefined || textAt < at) return false;
    this.landing.delete(id);
    this.text.delete(id);
    return true;
  }

  clear() {
    this.text.clear();
    this.landing.clear();
  }
}
