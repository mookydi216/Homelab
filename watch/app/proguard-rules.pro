# Meshtastic protobufs (lite runtime): generated message fields are read by reflection-free schema tables,
# but R8 must keep the field names the lite runtime looks up.
-keep class * extends com.google.protobuf.GeneratedMessageLite { <fields>; }
-dontwarn com.google.protobuf.**
