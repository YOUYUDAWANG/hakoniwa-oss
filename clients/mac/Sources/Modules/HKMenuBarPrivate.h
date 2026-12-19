#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

/// macOS 27+ 原生菜单栏可见性断言桥接（基于 MIT 开源项目 stepn1k/CapyBar 的 MenuBarClientCore 方案）。
/// 原理：运行时 dlopen 加载私有框架 MenuBarClientCore，通过 MBAssessmentModeAssertion
/// 向系统 MenuBarAgent 声明允许绘制的 bundleID 白名单；进程退出或崩溃时系统自动释放断言（Fail-Open）。
NS_SWIFT_NAME(HKMenuBarPrivate)
@interface HKMenuBarPrivate : NSObject

@property (class, readonly) BOOL isAvailable;

+ (nullable NSObject *)activateAllowingBundleIdentifiers:(NSArray<NSString *> *)bundleIdentifiers
                                             systemItems:(NSArray<NSNumber *> *)systemItems
                                              completion:(void (^)(NSError *_Nullable error))completion
    NS_SWIFT_NAME(activate(allowing:systemItems:completion:));

+ (void)invalidate:(nullable NSObject *)assertion;

@end

NS_ASSUME_NONNULL_END
