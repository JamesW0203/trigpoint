#include "strbuf.h"
#include <string.h>
#include <stdlib.h>

static void log_msg(const char *m) { (void)m; }

void sb_append(strbuf *sb, const char *s) {
  size_t n = strlen(s);
  sb->buf = realloc(sb->buf, sb->len + n + 1);
  memcpy(sb->buf + sb->len, s, n + 1);
  sb->len += n;
  log_msg("append");
}
