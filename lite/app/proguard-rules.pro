# JSch loads its ciphers, key exchanges and signatures by class name (from its config strings).
# Review BUILD-07: the mini apps keep only those reflectively created implementations (their public
# no-argument constructors) instead of all ~317 JSch classes; R8 strips the rest when nothing uses SSH.
-keep class * implements com.jcraft.jsch.Cipher { public <init>(); }
-keep class * implements com.jcraft.jsch.MAC { public <init>(); }
-keep class * implements com.jcraft.jsch.HASH { public <init>(); }
-keep class * implements com.jcraft.jsch.Random { public <init>(); }
-keep class * implements com.jcraft.jsch.Compression { public <init>(); }
-keep class * implements com.jcraft.jsch.Signature { public <init>(); }
-keep class * implements com.jcraft.jsch.SignatureRSA { public <init>(); }
-keep class * implements com.jcraft.jsch.SignatureDSA { public <init>(); }
-keep class * implements com.jcraft.jsch.SignatureECDSA { public <init>(); }
-keep class * implements com.jcraft.jsch.SignatureEdDSA { public <init>(); }
-keep class * implements com.jcraft.jsch.DH { public <init>(); }
-keep class * implements com.jcraft.jsch.ECDH { public <init>(); }
-keep class * implements com.jcraft.jsch.XDH { public <init>(); }
-keep class * implements com.jcraft.jsch.KEM { public <init>(); }
-keep class * implements com.jcraft.jsch.PBKDF { public <init>(); }
-keep class * implements com.jcraft.jsch.PBKDF2 { public <init>(); }
-keep class * implements com.jcraft.jsch.KeyPairGenRSA { public <init>(); }
-keep class * implements com.jcraft.jsch.KeyPairGenDSA { public <init>(); }
-keep class * implements com.jcraft.jsch.KeyPairGenECDSA { public <init>(); }
-keep class * implements com.jcraft.jsch.KeyPairGenEdDSA { public <init>(); }
-keep class * extends com.jcraft.jsch.KeyExchange { public <init>(); }
-keep class * extends com.jcraft.jsch.UserAuth { public <init>(); }
# Optional extras JSch can use when present (we don't ship them).
-dontwarn com.jcraft.jsch.**
-dontwarn org.bouncycastle.**
-dontwarn org.newsclub.**
-dontwarn com.sun.jna.**
-dontwarn org.apache.logging.log4j.**
-dontwarn org.slf4j.**
-dontwarn org.ietf.jgss.**
-dontwarn javax.naming.**
