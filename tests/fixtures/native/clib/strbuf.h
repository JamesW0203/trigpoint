/* A growable string buffer. */
#ifndef STRBUF_H
#define STRBUF_H
#include <stddef.h>

typedef struct strbuf {
  char *buf;
  size_t len;
} strbuf;

void sb_append(strbuf *sb, const char *s);
#endif
