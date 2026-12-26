# Chronoclip

Chronoclip turns recorded UniFi Protect footage into export artifacts and can repeat that work for each completed calendar day.

## Language

**Daily Automation**:
A named, durable intent to export every completed calendar day for a chosen set of cameras according to one captured timezone.
_Avoid_: Daily schedule, recurring job

**Export Job**:
The export of one camera over one time range into one Export Artifact.
_Avoid_: Download, task

**Export Artifact**:
The validated MP4 produced by an Export Job.
_Avoid_: Output file, video file

**Processed Day**:
A calendar day for which a Daily Automation produced every Export Artifact. A stopped automation may finish and process its current day, and deleting one of that day's Export Artifacts does not make the day unprocessed.
_Avoid_: Completed date, last run

**Long-Term Timelapse**:
A named, durable intent to save frames from one camera at the same times every day, for as long as the owner wants.
_Avoid_: Project, snapshot schedule

**Saved Frame**:
One full-resolution image taken from a recording for a Long-Term Timelapse. It outlives the recording in Protect.
_Avoid_: Snapshot, thumbnail

**Kept Export**:
An Export Artifact the owner has marked so that retention never deletes it.
_Avoid_: Favorite, pinned
