include_guard(GLOBAL)

# CM0 BSP 0.1.0 contains the runtime libraries but omits the development
# headers and linker symlinks needed by the C++ control service. Keep a small
# build-only overlay beside the BSP cache and link against the BSP runtimes.
function(_lilygo_ui_use_extract_deb mirror path sha256 destination)
    get_filename_component(_name "${path}" NAME)
    set(_archive "${CM0_BSP_CACHE_DIR}/transport/trixie-arm64-v1/archives/${_name}")
    set(_actual "")
    if(EXISTS "${_archive}")
        file(SHA256 "${_archive}" _actual)
    endif()
    if(NOT _actual STREQUAL sha256)
        file(DOWNLOAD "${mirror}/${path}" "${_archive}"
            EXPECTED_HASH "SHA256=${sha256}" TLS_VERIFY ON
            TIMEOUT 180 INACTIVITY_TIMEOUT 60)
    endif()
    set(_unpack "${_lilygo_ui_use_cache}/package.extracting")
    file(REMOVE_RECURSE "${_unpack}")
    file(MAKE_DIRECTORY "${_unpack}")
    file(ARCHIVE_EXTRACT INPUT "${_archive}" DESTINATION "${_unpack}")
    file(GLOB _payloads "${_unpack}/data.tar.*")
    list(LENGTH _payloads _count)
    if(NOT _count EQUAL 1)
        message(FATAL_ERROR "No unique data archive in ${_name}")
    endif()
    list(GET _payloads 0 _payload)
    file(MAKE_DIRECTORY "${destination}")
    file(ARCHIVE_EXTRACT INPUT "${_payload}" DESTINATION "${destination}")
    file(REMOVE_RECURSE "${_unpack}")
endfunction()

function(lilygo_ui_use_prepare_cm0_dependencies)
    if(NOT CMAKE_CROSSCOMPILING OR NOT CM0_BSP_VERSION STREQUAL "0.1.0" OR
       NOT CM0_BSP_CACHE_DIR OR NOT CMAKE_SYSTEM_PROCESSOR STREQUAL "aarch64")
        return()
    endif()

    set(_multiarch aarch64-linux-gnu)
    set(_bsp_libdir "${CMAKE_SYSROOT}/usr/lib/${_multiarch}")
    if(EXISTS "${CMAKE_SYSROOT}/usr/include/openssl/ssl.h" AND
       EXISTS "${CMAKE_SYSROOT}/usr/include/zlib.h" AND
       EXISTS "${_bsp_libdir}/libssl.so" AND
       EXISTS "${_bsp_libdir}/libz.so")
        return()
    endif()

    set(_lilygo_ui_use_cache "${CM0_BSP_CACHE_DIR}/control-service/trixie-arm64-v1")
    set(_root "${_lilygo_ui_use_cache}/sysroot")
    file(SHA256 "${CMAKE_CURRENT_FUNCTION_LIST_FILE}" _manifest)
    string(SHA256 _manifest "${_manifest};${CMAKE_SYSROOT}")
    set(_lilygo_ui_use_archive_cache "${CM0_BSP_CACHE_DIR}/transport/trixie-arm64-v1")
    file(MAKE_DIRECTORY "${_lilygo_ui_use_cache}/archives" "${_lilygo_ui_use_archive_cache}/archives")
    file(LOCK "${_lilygo_ui_use_cache}" DIRECTORY GUARD FUNCTION TIMEOUT 180)
    set(_saved "")
    if(EXISTS "${_root}/.manifest-sha256")
        file(READ "${_root}/.manifest-sha256" _saved)
    endif()
    if(NOT _saved STREQUAL _manifest)
        set(_lilygo_ui_use_stage "${_lilygo_ui_use_cache}/sysroot.extracting")
        file(REMOVE_RECURSE "${_lilygo_ui_use_stage}")
        file(MAKE_DIRECTORY "${_lilygo_ui_use_stage}")
        _lilygo_ui_use_extract_deb(
            "https://archive.raspberrypi.com/debian"
            "pool/main/o/openssl/libssl-dev_3.5.7-1~deb13u3+rpt1_arm64.deb"
            "696b24efbcb13b3f6654709914a2449fc3c18d6d7d08f2149e2a44e38eb29e20"
            "${_root}")
        _lilygo_ui_use_extract_deb(
            "https://snapshot.debian.org/archive/debian/20241103T025904Z"
            "pool/main/z/zlib/zlib1g-dev_1.3.dfsg+really1.3.1-1+b1_arm64.deb"
            "745ebcf1fa115e230af76216355d7290a24f1790fe3780249b519c0e4d30534f"
            "${_root}")
        foreach(_library IN ITEMS libssl.so.3 libcrypto.so.3 libz.so.1)
            if(NOT EXISTS "${_bsp_libdir}/${_library}")
                message(FATAL_ERROR "Pinned CM0 BSP runtime is missing: ${_bsp_libdir}/${_library}")
            endif()
            string(REGEX REPLACE "\\.so\\..*$" ".so" _link_name "${_library}")
            set(_link "${_root}/usr/lib/${_multiarch}/${_link_name}")
            file(REMOVE "${_link}")
            file(CREATE_LINK "${_bsp_libdir}/${_library}" "${_link}" SYMBOLIC)
        endforeach()
        file(WRITE "${_root}/.manifest-sha256" "${_manifest}\n")
    endif()

    file(RELATIVE_PATH _relative_root "${CMAKE_SYSROOT}" "${_root}")
    list(PREPEND CMAKE_FIND_ROOT_PATH "${_root}")
    set(CMAKE_FIND_ROOT_PATH "${CMAKE_FIND_ROOT_PATH}" PARENT_SCOPE)
    set(CMAKE_C_STANDARD_INCLUDE_DIRECTORIES
        "${CMAKE_SYSROOT}/usr/include/${_multiarch};${_root}/usr/include/${_multiarch}"
        CACHE STRING "Target C system include directories" FORCE)
    set(CMAKE_CXX_STANDARD_INCLUDE_DIRECTORIES
        "${CMAKE_SYSROOT}/usr/include/${_multiarch};${_root}/usr/include/${_multiarch}"
        CACHE STRING "Target C++ system include directories" FORCE)
    set(ENV{PKG_CONFIG_PATH} "${_root}/usr/lib/${_multiarch}/pkgconfig:$ENV{PKG_CONFIG_PATH}")
    message(STATUS "LILYGO UI Use: using cached CM0 development dependencies")
endfunction()
