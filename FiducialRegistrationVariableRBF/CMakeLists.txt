
#-----------------------------------------------------------------------------
set(MODULE_NAME FiducialRegistrationVariableRBF)

#-----------------------------------------------------------------------------
# Scripted (Python) CLI: FiducialRegistrationVariableRBF.py + .xml are copied
# to the cli-modules directory and run with Slicer's python interpreter.
SlicerMacroBuildScriptedCLI(
  NAME ${MODULE_NAME}
  )

#-----------------------------------------------------------------------------
if(BUILD_TESTING)
  add_subdirectory(Testing)
endif()
