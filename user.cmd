@echo off
rem Manage console login accounts. Usage from anywhere:
rem   user add <username>      create / reset a password (prompts twice)
rem   user list                list accounts
rem   user remove <username>   delete an account
rem Pins PYTHONPATH to src and the db to the project's event_video_cutter.sqlite so it
rem works regardless of the current directory.
setlocal
set "PYTHONPATH=%~dp0src"
py -m event_video_cutter.auth_cli --db "%~dp0event_video_cutter.sqlite" %*
