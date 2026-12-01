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

  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  set(http_test_args)
  if(NOT EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/../../cpp-sdk/include/absmartly/switchback.h")
    list(APPEND http_test_args --no-switchback)
  endif()
  add_test(NAME http-regressions
    COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/test_payload_http.py
      --server-binary $<TARGET_FILE:cpp-wrapper> ${http_test_args} -v)
  set_tests_properties(http-regressions PROPERTIES TIMEOUT 90)
endif()
