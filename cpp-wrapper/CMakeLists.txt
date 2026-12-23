cmake_minimum_required(VERSION 3.16)
project(cpp-wrapper LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

include(FetchContent)

FetchContent_Declare(
  httplib
  URL https://github.com/yhirose/cpp-httplib/archive/refs/tags/v0.15.3.tar.gz
)
FetchContent_MakeAvailable(httplib)

set(ABSMARTLY_BUILD_TESTS OFF CACHE BOOL "" FORCE)
add_subdirectory(${CMAKE_CURRENT_SOURCE_DIR}/../../cpp-sdk ${CMAKE_CURRENT_BINARY_DIR}/cpp-sdk)

add_executable(cpp-wrapper server.cpp)
target_link_libraries(cpp-wrapper PRIVATE absmartly-sdk httplib::httplib)

include(CTest)
if(BUILD_TESTING)
  add_executable(test-probes test_probes.cpp)
  target_link_libraries(test-probes PRIVATE absmartly-sdk)
  add_test(NAME probe-regressions COMMAND test-probes)
  add_executable(test-capabilities test_capabilities.cpp)
  target_link_libraries(test-capabilities PRIVATE absmartly-sdk httplib::httplib)
  add_test(NAME capabilities COMMAND test-capabilities)

  # The final-container CI step covers the payload routes; the build gates only the fallback.
  if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/../../cpp-sdk/include/absmartly/switchback.h")
    find_package(Python3 REQUIRED COMPONENTS Interpreter)
    add_test(NAME switchback-fallback-http
      COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/test_payload_http.py
        --server-binary $<TARGET_FILE:cpp-wrapper> --fallback-only -v)
    set_tests_properties(switchback-fallback-http PROPERTIES TIMEOUT 90)
  endif()
endif()
