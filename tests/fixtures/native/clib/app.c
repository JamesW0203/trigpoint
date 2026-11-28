#include <stdio.h>
#include "strbuf.h"

static void log_msg(const char *m) { puts(m); }

int run(void) {
  strbuf sb = {0};
  sb_append(&sb, "hi");
  log_msg(sb.buf);
  return 0;
}
