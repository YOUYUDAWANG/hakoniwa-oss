#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

/// 零权限 AppleSMC 硬件传感器只读桥接（CPU/GPU 芯片温度、风扇实时 RPM、整机功耗 W）。
@interface HKHardwareSensors : NSObject

+ (NSDictionary<NSString *, id> *)readSMCSnapshot;

@end

NS_ASSUME_NONNULL_END
