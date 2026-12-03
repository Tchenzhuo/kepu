from .cli import main

if __name__ == "__main__":   # guard: compose workers (spawn) re-import this module and must not start a build
    main()
