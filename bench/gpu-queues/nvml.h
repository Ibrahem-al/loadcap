/* stand-in for the few NVML calls that GPU Task Spooler makes */
typedef int nvmlReturn_t; typedef int nvmlDevice_t; typedef struct { unsigned long long total, free, used; } nvmlMemory_t;
#define NVML_SUCCESS 0
nvmlReturn_t nvmlInit(void); nvmlReturn_t nvmlShutdown(void); const char *nvmlErrorString(nvmlReturn_t);
nvmlReturn_t nvmlDeviceGetCount_v2(unsigned int *); nvmlReturn_t nvmlDeviceGetHandleByIndex_v2(unsigned int, nvmlDevice_t *);
nvmlReturn_t nvmlDeviceGetMemoryInfo(nvmlDevice_t, nvmlMemory_t *);
