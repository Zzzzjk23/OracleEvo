/* A small shell for SQLite versions whose own shell lacks ".print" or ".mode quote" (before 2017).
** It links against the library of the version under test and prints what the newer shells print for the script format of
** tools/run_sql.py: "##STMT n" marks, quote mode, and "Error: near line N: ..." on stderr. No engine code lives here.
** Usage: sqlite3 [-batch] [-init FILE] DATABASE < script
*/
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "sqlite3.h"

static void print_value(sqlite3_stmt *s, int i){
  switch( sqlite3_column_type(s, i) ){
    case SQLITE_INTEGER: printf("%lld", (long long)sqlite3_column_int64(s, i)); break;
    case SQLITE_NULL: fputs("NULL", stdout); break;
    case SQLITE_FLOAT: {
      char z[64];
      double r = sqlite3_column_double(s, i);
      if( r>1.7976931348623157e308 ){ fputs("1e999", stdout); break; }
      if( r<-1.7976931348623157e308 ){ fputs("-1e999", stdout); break; }
      snprintf(z, sizeof z, "%.15g", r);
      if( strtod(z, 0)!=r ) snprintf(z, sizeof z, "%.17g", r);
      if( strpbrk(z, ".eE")==0 ) strcat(z, ".0");
      fputs(z, stdout);
      break;
    }
    case SQLITE_BLOB: {
      const unsigned char *b = sqlite3_column_blob(s, i);
      int k, n = sqlite3_column_bytes(s, i);
      fputs("X'", stdout);
      for(k=0; k<n; k++) printf("%02x", b[k]);
      putchar('\'');
      break;
    }
    default: {
      const char *z = (const char*)sqlite3_column_text(s, i);
      putchar('\'');
      for(; z && *z; z++){ if( *z=='\'' ) putchar('\''); putchar(*z); }
      putchar('\'');
    }
  }
}

/* Runs every statement of one script item. Returns the number of errors, at most one, like the original shell. */
static int run(sqlite3 *db, const char *sql, int line){
  while( *sql ){
    sqlite3_stmt *s = 0;
    const char *tail = 0;
    int rc = sqlite3_prepare(db, sql, -1, &s, &tail);
    if( rc==SQLITE_OK && s ){
      while( (rc = sqlite3_step(s))==SQLITE_ROW ){
        int i, n = sqlite3_column_count(s);
        for(i=0; i<n; i++){ if( i ) putchar(','); print_value(s, i); }
        putchar('\n');
      }
      rc = sqlite3_finalize(s);
    }
    fflush(stdout);
    if( rc!=SQLITE_OK ){
      fprintf(stderr, "Error: near line %d: %s\n", line, sqlite3_errmsg(db));
      return 1;
    }
    if( !tail || tail==sql ) break;
    sql = tail;
  }
  return 0;
}

int main(int argc, char **argv){
  sqlite3 *db = 0;
  const char *file = ":memory:";
  char *line = 0, *sql = 0;
  size_t cap = 0, used = 0, room = 0;
  long got;
  int i, lineno = 0, start = 0, errors = 0;
  for(i=1; i<argc; i++){
    if( strcmp(argv[i], "-version")==0 ){ puts(sqlite3_libversion()); return 0; }
    if( strcmp(argv[i], "-init")==0 ){ i++; continue; }
    if( argv[i][0]!='-' ) file = argv[i];
  }
  if( sqlite3_open(file, &db)!=SQLITE_OK ){ fprintf(stderr, "Error: cannot open %s\n", file); return 1; }
  while( (got = getline(&line, &cap, stdin))>=0 ){
    lineno++;
    if( used==0 ){
      const char *z = line;
      while( isspace((unsigned char)*z) ) z++;
      if( *z==0 ) continue;
      if( *z=='.' ){
        if( strncmp(z, ".print ", 7)==0 ){ fputs(z+7, stdout); fflush(stdout); }
        else if( strncmp(z, ".mode", 5) && strncmp(z, ".headers", 8) ){ fprintf(stderr, "Error: near line %d: unsupported command\n", lineno); errors++; }
        continue;
      }
      start = lineno;
    }
    if( used+got+1>room ){
      room = (used+got+1)*2;
      sql = realloc(sql, room);
      if( !sql ) return 1;
    }
    memcpy(sql+used, line, got+1);
    used += got;
    if( sqlite3_complete(sql) ){ errors += run(db, sql, start); used = 0; }
  }
  if( used ) errors += run(db, sql, start);
  sqlite3_close(db);
  return errors>0;
}
