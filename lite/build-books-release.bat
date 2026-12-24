@echo off
set "JAVA_HOME=%USERPROFILE%\.jdks\jdk-17.0.21.0.2+1"
set "HOMELAB_KEYSTORE=C:\Users\d\kicad-projects\Homelab-signing\homelab-signing.keystore"
set "HOMELAB_KEYSTORE_PASSWORD=android"
set "HOMELAB_KEY_ALIAS=androiddebugkey"
set "HOMELAB_KEY_PASSWORD=android"
cd /d "C:\Users\d\kicad-projects\Homelab-github\lite"
gradlew.bat --console=plain assembleBooksRelease
