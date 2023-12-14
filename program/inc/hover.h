#pragma once

#include "vehicle.h"

class Hover : public Vehicle
{
	typedef Vehicle Parent;

	DECLARE_PERSISTENT(Hover);

public:
	struct HoverData : public VehicleData
	{
	private:
		typedef VehicleData Parent;

	public:
		float hoverHeight;

		void pack(BitStream* stream) override;
		void unpack(BitStream* stream) override;
	};

public: //private:
	HoverData* data;
	Player* pilot;
	Player* lastPilot;
	float bounce;
	float bounceDir;
	Point3F velocity;
	float pitch;
	
	virtual void dismount()
	{
		lastPilot = pilot;
		pilot = NULL;
	}

	virtual void updateMovement()
	{
		Parent::updateMovement(0.032f);
	}
	
	virtual void setDesiredZ(float adjust);
	virtual void dynamics(float adjust);

	bool initResources(GameBaseData* in_data) override;
	void clientProcess(DWORD curTime) override;
	void serverProcess(DWORD) override;
	bool updateMove(PlayerMove*, float interval) override;
	bool processCollision(SimMovementInfo* info) override;
	Error read(StreamIO& sio, int, int) override;
	Error write(StreamIO& sio, int, int) override;
	int getDatGroup() override;
};
