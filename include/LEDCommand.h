#pragma once
#include <Arduino.h>

typedef std::function<void(void)> Runnable;
class LEDCommand {
    private:
        Runnable taskToRun;
        bool runsForever;
        String commandName;
        int runTimes = -1;

    public:
        LEDCommand(Runnable taskToRun, bool runsForever, String commandName);
        LEDCommand(Runnable taskToRun, int runTimes, String commandName);
        LEDCommand(Runnable&& taskToRun, String commandName);
        bool hasEnded();
        void execute() const;
        const String& getName() const;
};
