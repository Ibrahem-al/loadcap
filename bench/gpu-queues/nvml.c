#include <stdio.h>
#include <signal.h>
#include <errno.h>
#include "nvml.h"
nvmlReturn_t nvmlInit(void){return 0;} nvmlReturn_t nvmlShutdown(void){return 0;} const char *nvmlErrorString(nvmlReturn_t r){return "stand-in";}
nvmlReturn_t nvmlDeviceGetCount_v2(unsigned int *n){*n=2;return 0;}
nvmlReturn_t nvmlDeviceGetHandleByIndex_v2(unsigned int i, nvmlDevice_t *d){*d=i;return 0;}
nvmlReturn_t nvmlDeviceGetMemoryInfo(nvmlDevice_t d, nvmlMemory_t *m){char p[99];int pid=0;FILE *f;sprintf(p,"/srv/t/cards/%d",d);f=fopen(p,"r");
 if(f){if(fscanf(f,"%d",&pid)!=1)pid=0;fclose(f);} m->total=24ull<<30; m->used=(pid&&(!kill(pid,0)||errno==EPERM))?20ull<<30:0; m->free=m->total-m->used; return 0;}
