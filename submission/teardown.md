# Teardown confirmation

- **Cloud resources:** none were created, so nothing needs decommissioning.
- **Cloud accounts:** none were opened for this project, so none need closing.
- **API keys:** none were used, so none need revoking.

Event Watchdog runs entirely on a local machine. Its only data is a SQLite file in `data/`, which is not in the repository. To remove everything, stop the app with Ctrl+C and delete the project folder.
