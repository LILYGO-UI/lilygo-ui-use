find_program(LPM_EXECUTABLE NAMES lpm REQUIRED)
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/lpm.toml")
set(_metadata "${CMAKE_CURRENT_BINARY_DIR}/lpm_metadata.cmake")
execute_process(
  COMMAND "${LPM_EXECUTABLE}" metadata --format cmake --output "${_metadata}"
  WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
  COMMAND_ERROR_IS_FATAL ANY)
include("${_metadata}")
