"""Entry point for Jovy RE-7500 Control & Profiler."""

from jovy_gui import JovyApp


def main() -> None:
    app = JovyApp()
    app.mainloop()


if __name__ == "__main__":
    main()
