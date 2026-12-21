/*
** 分歧信号第 0 步的覆盖计数运行时（由 phase2/divergence.py 编译链接，不改 SQLite 源码）。
**
** sqlite3.c 用 gcc -fsanitize-coverage=trace-pc 编译后，每个基本块开头调用 __sanitizer_cov_trace_pc()。
** 这里只给环境变量 COV_SITES 指向的文件里列出的返回地址计数：每行一个十六进制地址，第 k 行是第 k 号槽位（从 1 起）。
** SQL 函数 cov_mark() 把当前计数追加写进 COV_OUT（一段一行："S 段号 槽位:次数 ..."，只写非零项）并清零；
** 进程正常退出时再写最后一段。用 -DSQLITE_EXTRA_INIT=cov_extra_init 在 sqlite3_initialize 末尾注册 cov_mark。
** 没有设置 COV_SITES 或 COV_OUT 时什么也不计。
*/
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include "sqlite3.h"

static uintptr_t g_lo = 1, g_hi = 0;   /* 空区间：加载完成前不计数 */
static uint32_t *g_map;                /* 地址 - g_lo → 槽位号，0 = 不计 */
static uint32_t *g_cnt;                /* 槽位号 → 次数 */
static uint32_t g_nslot;
static FILE *g_out;
static unsigned g_seq;

void __sanitizer_cov_trace_pc(void){
  uintptr_t pc = (uintptr_t)__builtin_return_address(0);
  if( pc>=g_lo && pc<=g_hi ){
    uint32_t s = g_map[pc-g_lo];
    if( s ) g_cnt[s]++;
  }
}

static void cov_dump(void){
  uint32_t i;
  if( !g_out ) return;
  fprintf(g_out, "S %u", g_seq++);
  for(i=1; i<=g_nslot; i++){
    if( g_cnt[i] ){
      fprintf(g_out, " %u:%u", i, g_cnt[i]);
      g_cnt[i] = 0;
    }
  }
  fputc('\n', g_out);
  fflush(g_out);
}

__attribute__((constructor)) static void cov_load(void){
  const char *zSites = getenv("COV_SITES");
  const char *zOut = getenv("COV_OUT");
  unsigned long long a;
  uintptr_t lo = UINTPTR_MAX, hi = 0, *addr;
  uint32_t n = 0, k = 0;
  FILE *f;
  if( !zSites || !zOut ) return;
  f = fopen(zSites, "r");
  if( !f ) return;
  while( fscanf(f, "%llx", &a)==1 ){
    n++;
    if( a<lo ) lo = (uintptr_t)a;
    if( a>hi ) hi = (uintptr_t)a;
  }
  if( n==0 ){ fclose(f); return; }
  addr = malloc(sizeof(uintptr_t)*n);
  rewind(f);
  while( k<n && fscanf(f, "%llx", &a)==1 ) addr[k++] = (uintptr_t)a;
  fclose(f);
  g_map = calloc(hi-lo+1, sizeof(uint32_t));
  g_cnt = calloc(n+1, sizeof(uint32_t));
  if( !addr || !g_map || !g_cnt ) return;
  for(k=0; k<n; k++) g_map[addr[k]-lo] = k+1;
  free(addr);
  g_nslot = n;
  g_out = fopen(zOut, "w");
  if( !g_out ) return;
  g_lo = lo;                             /* 最后才打开计数 */
  g_hi = hi;
}

__attribute__((destructor)) static void cov_fini(void){
  cov_dump();
  if( g_out ){ fclose(g_out); g_out = 0; }
}

static void cov_mark_func(sqlite3_context *ctx, int argc, sqlite3_value **argv){
  (void)argc; (void)argv;
  cov_dump();
  sqlite3_result_null(ctx);
}

static int cov_register(sqlite3 *db, char **pzErr, const void *pApi){
  (void)pzErr; (void)pApi;
  return sqlite3_create_function(db, "cov_mark", 0, SQLITE_UTF8, 0, cov_mark_func, 0, 0);
}

int cov_extra_init(const char *z){
  (void)z;
  return sqlite3_auto_extension((void(*)(void))cov_register);
}
