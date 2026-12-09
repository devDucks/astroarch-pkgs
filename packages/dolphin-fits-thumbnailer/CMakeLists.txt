cmake_minimum_required(VERSION 3.20)
project(kio-fits-thumbnailer VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

find_package(ECM 6.0 REQUIRED NO_MODULE)
set(CMAKE_MODULE_PATH ${ECM_MODULE_PATH})
include(KDEInstallDirs)
include(KDECMakeSettings)

find_package(Qt6 REQUIRED COMPONENTS Gui)
find_package(KF6 REQUIRED COMPONENTS CoreAddons KIO)
find_package(PkgConfig REQUIRED)
pkg_check_modules(CFITSIO REQUIRED IMPORTED_TARGET cfitsio)

kcoreaddons_add_plugin(fitsthumbnail
    SOURCES fitsthumbnail.cpp
    INSTALL_NAMESPACE "kf6/thumbcreator")

target_link_libraries(fitsthumbnail
    KF6::KIOGui KF6::CoreAddons Qt6::Gui PkgConfig::CFITSIO)
