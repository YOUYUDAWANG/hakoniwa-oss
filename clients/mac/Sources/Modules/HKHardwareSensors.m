#import "HKHardwareSensors.h"

#import <IOKit/IOKitLib.h>
#import <string.h>

typedef struct {
    char major;
    char minor;
    char build;
    char reserved[1];
    uint16_t release;
} HKSMCVersion;

typedef struct {
    uint16_t version;
    uint16_t length;
    uint32_t cpuPLimit;
    uint32_t gpuPLimit;
    uint32_t memPLimit;
} HKSMCLimitData;

typedef struct {
    uint32_t dataSize;
    uint32_t dataType;
    char dataAttributes;
} HKSMCKeyInfo;

// 精确 80 字节 AppleSMC 参数结构体（已在 Apple Silicon macOS 27.2.1 实机验证）
typedef struct {
    uint32_t key;
    HKSMCVersion vers;
    HKSMCLimitData pLimitData;
    HKSMCKeyInfo keyInfo;
    char result;
    char status;
    char data8;
    uint32_t data32;
    uint8_t bytes[32];
} HKSMCParam;

static uint32_t HKFourCC(const char *s) {
    return ((uint32_t)(uint8_t)s[0] << 24)
         | ((uint32_t)(uint8_t)s[1] << 16)
         | ((uint32_t)(uint8_t)s[2] << 8)
         | ((uint32_t)(uint8_t)s[3]);
}

static BOOL HKSMCReadRaw(io_connect_t conn, const char *key, HKSMCParam *outParam) {
    HKSMCParam input;
    HKSMCParam info;
    memset(&input, 0, sizeof(input));
    memset(&info, 0, sizeof(info));
    memset(outParam, 0, sizeof(*outParam));

    input.key = HKFourCC(key);
    input.data8 = 9; // kSMCGetKeyInfo
    size_t size = sizeof(HKSMCParam);
    kern_return_t kr = IOConnectCallStructMethod(conn, 2, &input, size, &info, &size);
    if (kr != kIOReturnSuccess || info.result != 0 || info.keyInfo.dataSize == 0 || info.keyInfo.dataSize > 32) {
        return NO;
    }

    input.keyInfo.dataSize = info.keyInfo.dataSize;
    input.data8 = 5; // kSMCReadKey
    size = sizeof(HKSMCParam);
    kr = IOConnectCallStructMethod(conn, 2, &input, size, outParam, &size);
    if (kr != kIOReturnSuccess || outParam->result != 0) {
        return NO;
    }
    outParam->keyInfo = info.keyInfo;
    return YES;
}

static BOOL HKSMCDecodeFloat(const HKSMCParam *param, double *outVal) {
    uint32_t type = param->keyInfo.dataType;
    uint32_t sz = param->keyInfo.dataSize;
    if (type == HKFourCC("flt ") && sz == 4) {
        float f = 0;
        memcpy(&f, param->bytes, 4);
        if (isnan(f) || isinf(f)) { return NO; }
        *outVal = (double)f;
        return YES;
    }
    if (type == HKFourCC("sp78") && sz == 2) {
        int16_t raw = (int16_t)(((uint16_t)param->bytes[0] << 8) | param->bytes[1]);
        *outVal = (double)raw / 256.0;
        return YES;
    }
    if (type == HKFourCC("fpe2") && sz == 2) {
        uint16_t raw = (uint16_t)(((uint16_t)param->bytes[0] << 8) | param->bytes[1]);
        *outVal = (double)raw / 4.0;
        return YES;
    }
    if (type == HKFourCC("ui8 ") && sz == 1) {
        *outVal = (double)param->bytes[0];
        return YES;
    }
    if (type == HKFourCC("ui16") && sz == 2) {
        uint16_t raw = (uint16_t)(((uint16_t)param->bytes[0] << 8) | param->bytes[1]);
        *outVal = (double)raw;
        return YES;
    }
    return NO;
}

static BOOL HKSMCReadDouble(io_connect_t conn, const char *key, double *outVal) {
    HKSMCParam param;
    if (!HKSMCReadRaw(conn, key, &param)) { return NO; }
    return HKSMCDecodeFloat(&param, outVal);
}

static BOOL HKSMCReadAverageTemp(io_connect_t conn, const char *const *keys, double *outAvg) {
    double sum = 0;
    int count = 0;
    for (int i = 0; keys[i] != NULL; i++) {
        double v = 0;
        if (HKSMCReadDouble(conn, keys[i], &v) && v >= 15.0 && v <= 125.0) {
            sum += v;
            count += 1;
        }
    }
    if (count == 0) { return NO; }
    *outAvg = sum / (double)count;
    return YES;
}

@implementation HKHardwareSensors

+ (NSDictionary<NSString *, id> *)readSMCSnapshot {
    NSMutableDictionary<NSString *, id> *result = [NSMutableDictionary dictionary];
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("AppleSMC"));
    if (svc == MACH_PORT_NULL) { return result; }

    io_connect_t conn = MACH_PORT_NULL;
    kern_return_t kr = IOServiceOpen(svc, mach_task_self(), 0, &conn);
    IOObjectRelease(svc);
    if (kr != kIOReturnSuccess || conn == MACH_PORT_NULL) { return result; }

    // 1. CPU 芯片温度（覆盖 M1/M2/M3/M4 与 Intel 常见键）
    static const char *const kCPUTempKeys[] = {
        "Tp01", "Tp05", "Tp09", "Tp0T", "Tp0D", "Tp0H", "Tp0L", "Tp0P",
        "Te05", "Te0L", "Te0P", "Te0S", "TC0P", "TC0D", NULL
    };
    double cpuTemp = 0;
    if (HKSMCReadAverageTemp(conn, kCPUTempKeys, &cpuTemp)) {
        result[@"cpu_temp_c"] = @(cpuTemp);
    }

    // 2. GPU 芯片温度
    static const char *const kGPUTempKeys[] = {
        "Tg05", "Tg0D", "Tg0L", "Tg0T", "Tg0f", "Tg0j", "TG0P", NULL
    };
    double gpuTemp = 0;
    if (HKSMCReadAverageTemp(conn, kGPUTempKeys, &gpuTemp)) {
        result[@"gpu_temp_c"] = @(gpuTemp);
    }

    // 3. 风扇转速（FNum + F0Ac / F1Ac ...）
    double fanNumD = 0;
    if (HKSMCReadDouble(conn, "FNum", &fanNumD) && fanNumD >= 1.0 && fanNumD <= 4.0) {
        int fanCount = (int)fanNumD;
        NSMutableArray<NSNumber *> *rpms = [NSMutableArray arrayWithCapacity:fanCount];
        for (int i = 0; i < fanCount; i++) {
            char key[5] = { 'F', (char)('0' + i), 'A', 'c', '\0' };
            double rpm = 0;
            if (HKSMCReadDouble(conn, key, &rpm) && rpm >= 0.0 && rpm <= 15000.0) {
                [rpms addObject:@((int)llround(rpm))];
            }
        }
        if (rpms.count > 0) {
            result[@"fan_rpms"] = rpms;
        }
    }

    // 4. 整机实时功耗（PSTR 为 Apple Silicon 整机功耗，缺失时退回 PDTR）
    double watts = 0;
    if ((HKSMCReadDouble(conn, "PSTR", &watts) || HKSMCReadDouble(conn, "PDTR", &watts))
        && watts >= 0.1 && watts <= 300.0) {
        result[@"system_power_w"] = @(watts);
    }

    IOServiceClose(conn);
    return result;
}

@end
