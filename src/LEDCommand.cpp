#include <utility>

#include "LEDCommand.h"

LEDCommand::LEDCommand(Runnable taskToRun, bool runsForever, String commandName)
    : taskToRun(std::move(taskToRun)), runsForever(runsForever), commandName(std::move(commandName)) {}

LEDCommand::LEDCommand(Runnable toRun, int runTimes, String commandName)
    : taskToRun(std::move(toRun)), runsForever(false), commandName(std::move(commandName)), runTimes(runTimes) {}

LEDCommand::LEDCommand(Runnable&& toRun, String commandName)
    : taskToRun(std::move(toRun)), runsForever(true), commandName(std::move(commandName)) {}

bool LEDCommand::hasEnded() {
    if (runsForever) return false;

    return --runTimes <= 0;
}

void LEDCommand::execute() const {
    this->taskToRun();
}

const String& LEDCommand::getName() const {
    return this->commandName;
}
