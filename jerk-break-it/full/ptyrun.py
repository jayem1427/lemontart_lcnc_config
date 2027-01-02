import pty,sys,os
# gives LinuxCNC a terminal, so that its messages stay visible. Output goes to our stdout
sys.exit(os.waitstatus_to_exitcode(pty.spawn(sys.argv[1:])))
