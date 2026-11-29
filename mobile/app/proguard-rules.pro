-keepattributes *Annotation*, InnerClasses, Signature, EnclosingMethod
-keepattributes RuntimeVisibleAnnotations,AnnotationDefault
-dontnote kotlinx.serialization.AnnotationsKt

-if @kotlinx.serialization.Serializable class **
-keepclassmembers class <1> {
    static <1>$Companion Companion;
}

-if @kotlinx.serialization.Serializable class ** {
    static **$* *;
}
-keepnames class <2>$$serializer {
    static <2>$$serializer INSTANCE;
}

-if @kotlinx.serialization.Serializable class **
-keep class <1> { *; }

-keep,includedescriptorclasses class com.cortexia.monitor.**$$serializer { *; }
-keepclassmembers class com.cortexia.monitor.** {
    *** Companion;
}
-keep @kotlinx.serialization.Serializable class com.cortexia.monitor.** { *; }
-keep class com.cortexia.monitor.data.** { *; }
-keep class com.cortexia.monitor.alerts.AlertConfig { *; }
-keep class com.cortexia.monitor.alerts.AlertRecord { *; }
-keep class com.cortexia.monitor.alerts.AlertState { *; }
-keep class com.cortexia.monitor.alerts.MonitorWorker { *; }

-dontwarn okhttp3.**
-dontwarn okio.**
-dontwarn javax.annotation.**
-dontwarn org.conscrypt.**
-dontwarn org.bouncycastle.**
-dontwarn org.openjsse.**
-keepnames class okhttp3.internal.publicsuffix.PublicSuffixDatabase
