# Keep OkHttp safe
-dontwarn okhttp3.**
-dontwarn okio.**
-keepattributes Signature,InnerClasses,EnclosingMethod

# Keep Media3 / ExoPlayer classes referenced by reflection
-keep class androidx.media3.** { *; }
-dontwarn androidx.media3.**

# Keep ZXing safe
-dontwarn com.google.zxing.**

# Keep Coil safe
-dontwarn coil.**

# Preserve line numbers for cleaner crash logs if needed
-keepattributes SourceFile,LineNumberTable
