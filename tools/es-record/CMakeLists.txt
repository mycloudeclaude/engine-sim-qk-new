find_package(Threads REQUIRED)

add_executable(es-record
    main.cpp
    wav.h
)

target_link_libraries(es-record
    engine-sim-script-interpreter
    engine-sim
    simple-2d-constraint-solver
    csv-io
    Threads::Threads
)


target_include_directories(es-record
    PUBLIC ${PROJECT_SOURCE_DIR}/dependencies/submodules)
