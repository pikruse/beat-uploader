-- Runout.app: starts the server that build.sh put inside the app, and sits in the Dock while it runs.
--
-- It quits itself when the server stops (Quit on the page, or the tab closed with nothing left to do).
-- Quitting from the Dock stops the server too, after asking if anything is still going.

property pageURL : "http://127.0.0.1:8765"

on pidFile()
	return (POSIX path of (path to library folder from user domain)) & "Caches/Runout.pid"
end pidFile

on run
	set server to (POSIX path of (path to me)) & "Contents/Resources/server/runout"
	do shell script "LOG=\"$HOME/Library/Logs/Runout.log\"; [ \"$(stat -f %z \"$LOG\" 2>/dev/null || echo 0)\" -gt 1000000 ] && rm -f \"$LOG\"; echo \"-- $(date)\" >> \"$LOG\"; cd \"$HOME\"; nohup " & quoted form of server & " >> \"$LOG\" 2>&1 < /dev/null & echo $! > " & quoted form of pidFile()
end run

-- Clicking the Dock icon again reopens the page
on reopen
	do shell script "open " & pageURL
end reopen

on idle
	if not serverAlive() then quit
	return 3
end idle

on quit
	if serverAlive() then
		set busy to "0"
		try
			set busy to do shell script "curl -s -m 2 " & pageURL & "/api/busy || echo 0"
		end try
		if busy is not "0" and busy is not "" then
			try
				display dialog "Still working on " & busy & ". Quitting cancels what isn't done." buttons {"Keep Running", "Quit Anyway"} default button "Keep Running" with title "Runout" with icon caution
				if button returned of result is "Keep Running" then return
			on error number -128
				return
			end try
		end if
		try
			-- Ask nicely, give a render or upload up to 20 s to clean up, then end it
			do shell script "P=$(cat " & quoted form of pidFile() & "); curl -s -m 2 -X POST " & pageURL & "/api/quit > /dev/null; for i in $(seq 40); do ps -p $P -o command= | grep -q server/runout || exit 0; sleep 0.5; done; kill $P 2>/dev/null; true"
		end try
	end if
	continue quit
end quit

on serverAlive()
	try
		-- PID files go stale: make sure it's still our server and not a reused number
		do shell script "ps -p $(cat " & quoted form of pidFile() & ") -o command= | grep -q server/runout"
		return true
	on error
		return false
	end try
end serverAlive
