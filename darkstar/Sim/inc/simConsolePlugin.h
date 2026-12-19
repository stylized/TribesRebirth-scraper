//----------------------------------------------------------------------------

//----------------------------------------------------------------------------

#ifndef _SIMCONSOLEPLUGIN_H_
#define _SIMCONSOLEPLUGIN_H_

//----------------------------------------------------------------------------

#include "console.h"

class SimManager;

class SimConsolePlugin: public CMDCallback
{
protected:
	// This would normally be the client manager.
	SimManager* manager;
	CMDConsole* console;

public:
	SimConsolePlugin();
	virtual const char *consoleCallback(CMDConsole*,int id,int argc, const char *argv[]) override;
	virtual ~SimConsolePlugin();
	virtual void init();
	virtual void setManager(SimManager* mgr);
	virtual void startFrame();
	virtual void endFrame();
	void init(CMDConsole* con,SimManager* mgr);
};

#endif

