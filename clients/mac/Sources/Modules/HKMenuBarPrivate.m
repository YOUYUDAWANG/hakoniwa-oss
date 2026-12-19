#import "HKMenuBarPrivate.h"

#import <dispatch/dispatch.h>
#import <dlfcn.h>
#import <objc/runtime.h>
#import <string.h>

static const char *const kHKMenuBarFrameworkPath =
    "/System/Library/PrivateFrameworks/MenuBarClientCore.framework/MenuBarClientCore";

NS_ASSUME_NONNULL_BEGIN

@protocol HKMBAssessmentModeConfiguration <NSObject>
- (nullable instancetype)initWithAllowedSystemItems:(NSArray<NSNumber *> *)systemItems
                            allowedBundleIdentifiers:(NSArray<NSString *> *)bundleIdentifiers;
@end

@protocol HKMBAssessmentModeAssertion <NSObject>
- (void)activateWithConfiguration:(id<HKMBAssessmentModeConfiguration>)configuration
                completionHandler:(void (^)(NSError *_Nullable error))handler;
- (void)invalidate;
@end

NS_ASSUME_NONNULL_END

// ABI 签名校验（已在 macOS 27.2.1 / 26B131 验证）；若未来系统改签名则自动降级为不可用，绝不误调。
static BOOL HKHasMethod(Class cls, NSString *selector, const char *encoding) {
    Method method = class_getInstanceMethod(cls, NSSelectorFromString(selector));
    if (method == NULL) { return NO; }
    const char *actual = method_getTypeEncoding(method);
    return actual != NULL && strcmp(actual, encoding) == 0;
}

@implementation HKMenuBarPrivate

+ (BOOL)isAvailable {
    static BOOL available = NO;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        if (dlopen(kHKMenuBarFrameworkPath, RTLD_NOW | RTLD_LOCAL) == NULL) { return; }
        Class config = NSClassFromString(@"MBAssessmentModeConfiguration");
        Class assertion = NSClassFromString(@"MBAssessmentModeAssertion");
        available = config != Nil && assertion != Nil
            && HKHasMethod(config, @"initWithAllowedSystemItems:allowedBundleIdentifiers:", "@32@0:8@16@24")
            && HKHasMethod(assertion, @"init", "@16@0:8")
            && HKHasMethod(assertion, @"activateWithConfiguration:completionHandler:", "v32@0:8@16@?24")
            && HKHasMethod(assertion, @"invalidate", "v16@0:8");
    });
    return available;
}

+ (nullable NSObject *)activateAllowingBundleIdentifiers:(NSArray<NSString *> *)bundleIdentifiers
                                             systemItems:(NSArray<NSNumber *> *)systemItems
                                              completion:(void (^)(NSError *_Nullable))completion {
    if (!self.isAvailable) { return nil; }

    id<HKMBAssessmentModeConfiguration> config =
        [(id<HKMBAssessmentModeConfiguration>)[NSClassFromString(@"MBAssessmentModeConfiguration") alloc]
            initWithAllowedSystemItems:[systemItems copy]
              allowedBundleIdentifiers:[bundleIdentifiers copy]];
    if (config == nil) { return nil; }

    NSObject<HKMBAssessmentModeAssertion> *assertion =
        (NSObject<HKMBAssessmentModeAssertion> *)[[NSClassFromString(@"MBAssessmentModeAssertion") alloc] init];
    if (assertion == nil) { return nil; }

    [assertion activateWithConfiguration:config completionHandler:[completion copy]];
    return assertion;
}

+ (void)invalidate:(nullable NSObject *)assertion {
    if (assertion == nil || ![assertion respondsToSelector:@selector(invalidate)]) { return; }
    [(id<HKMBAssessmentModeAssertion>)assertion invalidate];
}

@end
