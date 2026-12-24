# JSch loads its ciphers, key exchanges and signatures by class name (from its config strings).
-keep class com.jcraft.jsch.** { *; }
# Optional extras JSch can use when present (we don't ship them).
-dontwarn com.jcraft.jsch.**
-dontwarn org.bouncycastle.**
-dontwarn org.newsclub.**
-dontwarn com.sun.jna.**
-dontwarn org.apache.logging.log4j.**
-dontwarn org.slf4j.**
-dontwarn org.ietf.jgss.**
-dontwarn javax.naming.**

# 2026-12-23: the parts of the manga screen must stay separate functions. Put back together they pass 256 registers, R8 8.5
# then writes code that Android's checker refuses, and the whole app closes when it is opened (3.97).
-keepclassmembers,allowshrinking,allowobfuscation class dev.homelab.phone.MangaUiKt { *** MangaScreen$*(...); }
