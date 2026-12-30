import asyncio
import websockets
import json
import argparse
import numpy as np

# This AI has a representation of the map and units, and updates the unit representation as it changes
import map
import unit
import random

import heapq
import math
import mobility

action_count = 0
class SignedScoreRewArt:
    def __init__(self, own_faction=None, scale=15.0):
        self.own_faction = own_faction
        self.scale = scale
    def engineeredReward(self, raw_reward, unitData=None, is_terminal = False):
        # Make this function just "return(reward)" to use raw rewards
        # not using role_sgn here, because the reward is already 
        # signed in AI18Fixed action_result
        return float(raw_reward) / self.scale


class PotentialShapingRewArt:
    """
    Score-preserving Potential-Based Reward Shaping (PBRS) on top of SignedScoreRewArt:
        r_t^Phi = (raw_delta / scale) + gamma * Phi_Blue(x_{t+1}) - Phi_Blue(x_t)
    with Phi_Blue(x_N) = 0 on terminal states, guaranteeing exact telescoping:
        sum_{t=0}^{N-1} gamma^t r_t^Phi = sum_{t=0}^{N-1} gamma^t r_t^0 - Phi_Blue(x_0).
    """

    def __init__(
        self,
        own_faction="blue",
        scale=15.0,
        gamma=1.0,
        eta=0.25,
        kappa=2.0,
        tau_blue=3.0,
        tau_red=4.0,
        mu_t=0.5,
        mu_z=1.0,
    ):
        self.own_faction = own_faction
        self.scale = float(scale)
        self.gamma = float(gamma)
        self.eta = float(eta)
        self.kappa = float(kappa)
        self.tau_blue = float(tau_blue)
        self.tau_red = float(tau_red)
        self.mu_t = float(mu_t)
        self.mu_z = float(mu_z)

        self.mapData = None
        self.city_ids = []
        self._dist_cache = {}  # (unit_type, city_id) -> {hex_id: movement_cost_in_turns}
        self.phi_prev = 0.0
        self.last_phi_pre = 0.0
        self._phi_initialized = False

    def reset_map(self, mapData):
        """Precomputes reverse multi-source Dijkstra distances to each city's 1-ring neighborhood N_c ONCE per episode."""
        self.mapData = mapData
        city_hexes = mapData.getCityHexes()
        self.city_ids = [h.id for h in city_hexes]
        self._dist_cache = {}
        self.phi_prev = 0.0
        self.last_phi_pre = 0.0
        self._phi_initialized = False

        # Precompute reverse neighbor adjacency once
        neighbors = {hid: map.getNeighborHexes(h, mapData) for hid, h in mapData.hexIndex.items()}

        for unit_type, terrain_costs in mobility.cost.items():
            for city_hex in city_hexes:
                # Defensive neighborhood N_c = city hex + its adjacent passable hexes
                nc_hexes = [city_hex] + [
                    nb for nb in neighbors[city_hex.id]
                    if math.isfinite(terrain_costs.get(nb.terrain, math.inf))
                ]
                dist = {}
                pq = []
                for h in nc_hexes:
                    dist[h.id] = 0.0
                    heapq.heappush(pq, (0.0, h.id))

                # Reverse Dijkstra: stepping u -> v has entry cost mobility.cost[unit_type][v.terrain] / 100.0
                while pq:
                    d_v, vid = heapq.heappop(pq)
                    if d_v > dist.get(vid, math.inf):
                        continue
                    v_hex = mapData.hexIndex[vid]
                    entry_cost = terrain_costs.get(v_hex.terrain, math.inf) / 100.0
                    if not math.isfinite(entry_cost):
                        continue
                    for u_hex in neighbors[vid]:
                        # u can only step into v if u itself is passable for this unit type
                        if not math.isfinite(terrain_costs.get(u_hex.terrain, math.inf)):
                            continue
                        nd = d_v + entry_cost
                        if nd < dist.get(u_hex.id, math.inf):
                            dist[u_hex.id] = nd
                            heapq.heappush(pq, (nd, u_hex.id))

                self._dist_cache[(unit_type, city_hex.id)] = dist

    def compute_phi(self, unitData, city_owners=None, is_terminal=False):
        """Computes Phi_Blue(x) / scale (in SignedScore units), returning 0.0 on terminal states."""
        if is_terminal or not self.city_ids or unitData is None:
            return 0.0

        city_owners = city_owners or {}
        units = unitData.units()
        total = 0.0

        for cid in self.city_ids:
            # 1. Blue saturating defensive coverage C_c(x) (Eq. eq-coverage)
            s_blue = 0.0
            t_red = 0.0
            for u in units:
                if u.ineffective or u.hex is None:
                    continue
                h_frac = float(u.currentStrength) / 100.0
                if h_frac <= 0.0:
                    continue
                d = self._dist_cache.get((u.type, cid), {}).get(u.hex.id, math.inf)
                if not math.isfinite(d):
                    continue
                if u.faction == self.own_faction:
                    s_blue += h_frac * math.exp(-d / self.tau_blue)
                else:
                    t_red += h_frac * math.exp(-d / self.tau_red)

            c_cov = 1.0 - math.exp(-s_blue / self.kappa)
            owner = city_owners.get(cid, None)
            not_owned = 1.0 if owner != self.own_faction else 0.0
            w_c = 15.0 * (1.0 + self.mu_t * t_red + self.mu_z * not_owned)
            total += w_c * c_cov

        return (self.eta / self.scale) * total

    def initialize_phi(self, unitData, city_owners=None):
        """Records Phi(x_0) at episode start before the first action."""
        self.phi_prev = self.compute_phi(unitData, city_owners=city_owners, is_terminal=False)
        self.last_phi_pre = self.phi_prev
        self._phi_initialized = True
        return self.phi_prev

    def engineeredReward(self, raw_reward, unitData=None, is_terminal=False, city_owners=None):
        r_base = float(raw_reward) / self.scale
        if not self._phi_initialized:
            # Safety fallback if initialize_phi was not called explicitly
            self.phi_prev = 0.0
            self._phi_initialized = True
        phi_pre = self.phi_prev
        self.last_phi_pre = phi_pre
        phi_next = 0.0 if is_terminal else self.compute_phi(unitData, city_owners=city_owners, is_terminal=False)
        r_shaped = r_base + self.gamma * phi_next - phi_pre
        self.phi_prev = phi_next
        return float(r_shaped)

class NoNegativesRewArt:
    def __init__(self, own_faction=None):
        self.negative_rewards = 0
    def engineeredReward(self, reward, unitData=None, is_terminal = False):
        # Make this function just "return(reward)" to use raw rewards
        if reward < 0:
            self.negative_rewards += 1
            # Negative rewards turn into zero
            return 0
        # Positive rewards get discounted based on the number of negative rewards
        base = 10
        reward_discount = base / (base + self.negative_rewards)
        return reward * reward_discount

class BoronRewArt:
    # Boron did not use a terminal bonus (equiv. to terminal_bonus=0)
    def __init__(self, own_faction, terminal_bonus=25):
        self.own_faction = own_faction
        self.original_strength = None
        self.terminal_bonus = terminal_bonus
    def _totalFriendlyStrength(self, ownFaction, unitData):
        sum = 0
        for unt in unitData.units():
            if not unt.ineffective and unt.faction==ownFaction:
                sum += unt.currentStrength
        return sum
    def engineeredReward(self, raw_reward, unitData, is_terminal = False):
        if self.original_strength is None:
            self.original_strength = self._totalFriendlyStrength(self.own_faction, unitData)
        current_strength = self._totalFriendlyStrength(self.own_faction, unitData)
        if raw_reward < 0:
            raw_reward = 0
        if is_terminal:
            # Experimental
            raw_reward += self.terminal_bonus
        return raw_reward * current_strength / self.original_strength

class AI:
    evenXOffsets18 = ((0,-1), (1,-1), (1,0), (0,1), (-1,0), (-1,-1),
                        (0,-2), (1,-2), (2,-1), (2,0), (2,1), (1,1), 
                        (0,2), (-1,1), (-2,1), (-2,0), (-2,-1), (-1,-2))
    oddXOffsets18 = ((0,-1), (1,0), (1,1), (0,1), (-1,1), (-1,0),
                        (0,-2), (1,-1), (2,-1), (2,0), (2,1), (1,2), 
                        (0,2), (-1,2), (-2,1), (-2,0), (-2,-1), (-1,-1))
    def __init__(self, role, kwargs={}):
        self.role = role
        self.rewart_class = BoronRewArt
        self.reset()
    def reset(self):
        self.accumulated_reward = 0
        self.last_terminal = None
        self.attempted_moveD = {}
        self.response_fn = None
        self.last_score = 0
        self.mapData = None
        self.unitData = None
        self.phaseCount = 0
        self.rewArt = self.rewart_class(self.role)
    def getNFeatures(self):
        return 3
    def nextMover(self):
        for un in self.unitData.units():
            if un.faction==self.role and not self.attempted_moveD[un.uniqueId] and not un.ineffective:
                return un
        return None
    def sendToServer(self, messageO):
        if self.response_fn:
            self.response_fn(messageO)
    def updateLocalState(self, obs):
        for unitObs in obs['units']:
            uniqueId = unitObs['faction'] + " " + unitObs['longName']
            un = self.unitData.unitIndex[ uniqueId ]
            un.partialObsUpdate( unitObs, self.unitData, self.mapData )
        reward = obs['status']['score'] - self.last_score
        # Reward must have its sign flipped if red is to be trained
        is_terminal = obs['status']['isTerminal']
        self.accumulated_reward += self.rewArt.engineeredReward(reward, self.unitData, is_terminal)
        self.last_score = obs['status']['score']
        self.city_owners = obs['status']['cityOwner']
    def process(self, message, response_fn):
        self.response_fn = response_fn # Store for later use
        msgD = json.loads(message)
        if msgD['type'] == "parameters":
            paramD = msgD['parameters']
            # reset state variables
            self.reset()
            self.mapData = map.MapData()
            self.unitData = unit.UnitData()
            self.rewArt = self.rewart_class(self.role)
            self.phase = None
            for unt in self.unitData.units():
                if unt.faction == self.role:
                    self.attempted_moveD[unt.uniqueId] = False           
            map.fromPortable(paramD['map'], self.mapData)
            unit.fromPortable(paramD['units'], self.unitData, self.mapData)
            self.maxPhases = paramD['score']['maxPhases']
            responseD = { "type":"role-request", "role":self.role}
        elif msgD['type'] == 'observation':
            obs = msgD['observation']
            self.last_terminal = obs['status']['isTerminal']
            self.score = obs['status']['score']
            if self.last_terminal:
                # Needed to provide final observation to gym agents
                self.updateLocalState(obs)
                responseD = {"type":"gym-pause"}
            elif obs['status']['onMove'] == self.role:
                if obs['status']['setupMode']:
                    self.phase = "setup"
                    responseD = { "type":"action", "action":{"type":"pass"} }
                else:
                    if self.phase != "move":
                        self.phase = "move"
                        self.phaseCount = obs['status']['phaseCount']
                        for unt in self.unitData.units():
                            if unt.faction == self.role:
                                self.attempted_moveD[unt.uniqueId] = False
                    self.updateLocalState(obs)
                    if self.nextMover():
                        responseD = {"type":"gym-pause"}
                    else: # Possibly no friendlies left alive
                        responseD = { "type":"action", "action":{"type":"pass"} }
            else:
                self.phase = "wait"
                responseD = None       
        elif msgD['type'] == 'reset':
            self.reset()
            responseD = None
        else:
            raise Exception(f'Unknown message type {msgD["type"]}')
        if responseD:
            return json.dumps(responseD)
    def feature(self, fn, type):
        count = 0
        self.arrayIndex = {}
        self.inverseIndex = []
        for hexId in self.mapData.hexIndex:
            self.arrayIndex[hexId] = count
            self.inverseIndex.append(hexId)
            count += 1
        dim = self.mapData.getDimensions()
        mat = np.zeros((dim['height'],dim['width']))
        if type=="hex":
            for hexId in self.mapData.hexIndex:
                hex = self.mapData.hexIndex[hexId]
                mat[hex.y_offset, hex.x_offset] = fn(hex)
        elif type=="unit":
            for unitId in self.unitData.unitIndex:
                unt = self.unitData.unitIndex[unitId]
                hex = unt.hex
                if hex:
                    mat[hex.y_offset, hex.x_offset] = fn(unt)
        else: # type=="owner"
            for hexId in self.city_owners:
                hex = self.mapData.hexIndex[hexId]
                mat[hex.y_offset, hex.x_offset] = fn(hexId, self.city_owners)
        return mat
    def action_result(self):
        done = self.last_terminal 
        reward = self.accumulated_reward
        self.accumulated_reward = 0
        info = {'score':self.last_score}
        return (self.observation(), reward, done, info)
    def observation(self):
        next_mover = self.nextMover()
        # if next_mover:
        #     mover_feature = self.feature(moverFeatureFactory(next_mover),"unit")
        # else:
        #     mover_feature = self.feature(lambda x:0,"hex")
        return np.stack( [
                            self.feature(moverFeatureFactory(next_mover),"unit"),
                            self.feature(blueUnitFeature,"unit"), 
                            self.feature(redUnitFeature,"unit")
                         ] )
    def noneOrEndMove(self):
        if self.nextMover():
            return None
        else:
            return { "type":"action", "action":{"type":"pass"} }
    def actionMessageDiscrete(self, action):
        # Action represents the six or 18 most adjacent hexes plus wait,
        # either in range 0..6 or 0..18
        global action_count
        action_count += 1
        mover = self.nextMover()
        self.attempted_moveD[mover.uniqueId] = True  
        if action==0:
            return self.noneOrEndMove() # wait
        hex = mover.hex
        moveTargets = mover.findMoveTargets(self.mapData, self.unitData)
        moveTargetIds = [hex.id for hex in moveTargets]
        fireTargets = mover.findFireTargets(self.unitData)
        if not moveTargets and not fireTargets:
            # No legal moves
            return self.noneOrEndMove()
        if hex.x_offset%2:
            delta = AI.oddXOffsets18[action-1]
        else:
            delta = AI.evenXOffsets18[action-1]
        to_hex_id = f'hex-{hex.x_offset+delta[0]}-{hex.y_offset+delta[1]}'
        if not to_hex_id in self.mapData.hexIndex:
            # Off-map move.
            return self.noneOrEndMove()
        to_hex = self.mapData.hexIndex[to_hex_id]
        if to_hex in moveTargets:
            return {"type":"action", "action":{"type":"move", "mover":mover.uniqueId, "destination":to_hex_id}}
        for fireTarget in fireTargets:
            if to_hex == fireTarget.hex:
                return {"type":"action", "action":{"type":"fire", "source":mover.uniqueId, "target":fireTarget.uniqueId}}
        # Illegal move request
        return self.noneOrEndMove()


    def get_action_mask(self, n_actions: int = 19) -> np.ndarray:
        """
        Returns a binary mask of shape (n_actions,) where 1 indicates a valid action and 0 indicates an invalid action.
        The first action (index 0) is always valid (wait), and the next 18 actions correspond to the 18 adjacent hexes.
        """
        mask = np.zeros(n_actions, dtype=bool)
        mask[0] = True  # Wait action is always valid
        mover = self.nextMover()
        if mover is None or mover.hex is None:
            # No mover available or mover has no hex, only wait is valid
            return mask
        

        legal_hexes = {unt.hex.id for unt in mover.findFireTargets(self.unitData)}
        legal_hexes.update(hex.id for hex in mover.findMoveTargets(self.mapData, self.unitData))

        hex = mover.hex
        offsets = (AI.oddXOffsets18 if (hex.x_offset % 2) else AI.evenXOffsets18)[:n_actions-1]

        for a in range(1, n_actions):
            dx, dy = offsets[a-1]
            to_hex_id = f'hex-{hex.x_offset + dx}-{hex.y_offset + dy}'
            if to_hex_id in legal_hexes:
                mask[a] = True

        return mask


class AIx2(AI):
    def __init__(self, role, kwargs):
        AI.__init__(self, role, kwargs)
    def observation(self):
        obs = AI.observation(self)
        shp = obs.shape
        new_shape = (shp[0], shp[1]*2+1, shp[2])
        mat = np.zeros(new_shape)
        for z in range(shp[0]):
            for y in range(shp[1]):
                for x in range(shp[2]):
                    mat[z, 2*y+(x%2), x] = obs[z,y,x]
        return mat

class AITwelve(AI):
    def __init__(self, role, kwargs):
        AI.__init__(self, role, kwargs)
    def observation(self):
        next_mover = self.nextMover()
        legal_move_hexes = self.legalMoveHexes(next_mover)
        return np.stack( [
                            self.feature(moverFeatureFactory(next_mover),"unit"),
                            self.feature(legalMoveFeatureFactory(legal_move_hexes),"hex"),
                            self.feature(blueUnitFeature,"unit"), 
                            self.feature(redUnitFeature,"unit"),
                            self.feature(unitTypeFeatureFactory("infantry"),"unit"),
                            self.feature(unitTypeFeatureFactory("mechinf"),"unit"),
                            self.feature(unitTypeFeatureFactory("armor"),"unit"),
                            self.feature(unitTypeFeatureFactory("artillery"),"unit"),
                            self.feature(terrainFeatureFactory("clear"),"hex"),
                            self.feature(terrainFeatureFactory("water"),"hex"),
                            self.feature(terrainFeatureFactory("rough"),"hex"),
                            self.feature(terrainFeatureFactory("urban"),"hex")
                         ] )
    def legalMoveHexes(self, mover):
        result = {}
        if mover:
            fireTargets = mover.findFireTargets(self.unitData)
            for unt in fireTargets:
                result[unt.hex.id] = True
            moveTargets = mover.findMoveTargets(self.mapData, self.unitData)
            for hex in moveTargets:
                result[hex.id] = True
        return result
    def getNFeatures(self):
        return 12


class AI13(AI):
    def __init__(self, role, kwargs):
        AI.__init__(self, role, kwargs)
    def observation(self):
        next_mover = self.nextMover()
        legal_move_hexes = self.legalMoveHexes(next_mover)
        phase_indicator = 0.9**self.phaseCount
        return np.stack( [
                            self.feature(moverFeatureFactory(next_mover),"unit"),
                            self.feature(legalMoveFeatureFactory(legal_move_hexes),"hex"),
                            self.feature(blueUnitFeature,"unit"), 
                            self.feature(redUnitFeature,"unit"),
                            self.feature(unitTypeFeatureFactory("infantry"),"unit"),
                            self.feature(unitTypeFeatureFactory("mechinf"),"unit"),
                            self.feature(unitTypeFeatureFactory("armor"),"unit"),
                            self.feature(unitTypeFeatureFactory("artillery"),"unit"),
                            self.feature(terrainFeatureFactory("clear"),"hex"),
                            self.feature(terrainFeatureFactory("water"),"hex"),
                            self.feature(terrainFeatureFactory("rough"),"hex"),
                            self.feature(terrainFeatureFactory("urban"),"hex"),
                            self.feature(constantFeatureFactory(phase_indicator),"hex")
                         ] )
    def legalMoveHexes(self, mover):
        result = {}
        if mover:
            fireTargets = mover.findFireTargets(self.unitData)
            for unt in fireTargets:
                result[unt.hex.id] = True
            moveTargets = mover.findMoveTargets(self.mapData, self.unitData)
            for hex in moveTargets:
                result[hex.id] = True
        return result
    def getNFeatures(self):
        return 13

class AI14(AI):
    def __init__(self, role, kwargs):
        AI.__init__(self, role, kwargs)
    def observation(self):
        next_mover = self.nextMover()
        legal_move_hexes = self.legalMoveHexes(next_mover)
        phase_indicator = 0.9**self.phaseCount
        return np.stack( [
                            self.feature(moverFeatureFactory(next_mover),"unit"),
                            self.feature(canMoveFeature,"unit"),
                            self.feature(legalMoveFeatureFactory(legal_move_hexes),"hex"),
                            self.feature(blueUnitFeature,"unit"), 
                            self.feature(redUnitFeature,"unit"),
                            self.feature(unitTypeFeatureFactory("infantry"),"unit"),
                            self.feature(unitTypeFeatureFactory("mechinf"),"unit"),
                            self.feature(unitTypeFeatureFactory("armor"),"unit"),
                            self.feature(unitTypeFeatureFactory("artillery"),"unit"),
                            self.feature(terrainFeatureFactory("clear"),"hex"),
                            self.feature(terrainFeatureFactory("water"),"hex"),
                            self.feature(terrainFeatureFactory("rough"),"hex"),
                            self.feature(terrainFeatureFactory("urban"),"hex"),
                            self.feature(constantFeatureFactory(phase_indicator),"hex")
                         ] )
    def legalMoveHexes(self, mover):
        result = {}
        if mover:
            fireTargets = mover.findFireTargets(self.unitData)
            for unt in fireTargets:
                result[unt.hex.id] = True
            moveTargets = mover.findMoveTargets(self.mapData, self.unitData)
            for hex in moveTargets:
                result[hex.id] = True
        return result
    def getNFeatures(self):
        return 14


class AI16(AI):
    def __init__(self, role, kwargs):
        AI.__init__(self, role, kwargs)
    def observation(self):
        next_mover = self.nextMover()
        legal_move_hexes = self.legalMoveHexes(next_mover)
        phase_indicator = 0.9**(self.maxPhases-1-self.phaseCount)
        return np.stack( [
                            self.feature(moverFeatureFactory(next_mover),"unit"),
                            self.feature(canMoveFeature,"unit"),
                            self.feature(legalMoveFeatureFactory(legal_move_hexes),"hex"),
                            self.feature(blueUnitFeature,"unit"), 
                            self.feature(redUnitFeature,"unit"),
                            self.feature(unitTypeFeatureFactory("infantry"),"unit"),
                            self.feature(unitTypeFeatureFactory("mechinf"),"unit"),
                            self.feature(unitTypeFeatureFactory("armor"),"unit"),
                            self.feature(unitTypeFeatureFactory("artillery"),"unit"),
                            self.feature(terrainFeatureFactory("clear"),"hex"),
                            self.feature(terrainFeatureFactory("water"),"hex"),
                            self.feature(terrainFeatureFactory("rough"),"hex"),
                            self.feature(terrainFeatureFactory("urban"),"hex"),
                            self.feature(cityOwnerFeatureFactory("blue"),"owner"),
                            self.feature(cityOwnerFeatureFactory("red"),"owner"),
                            self.feature(constantFeatureFactory(phase_indicator),"hex")
                         ] )
    def legalMoveHexes(self, mover):
        result = {}
        if mover:
            fireTargets = mover.findFireTargets(self.unitData)
            for unt in fireTargets:
                result[unt.hex.id] = True
            moveTargets = mover.findMoveTargets(self.mapData, self.unitData)
            for hex in moveTargets:
                result[hex.id] = True
        return result
    def getNFeatures(self):
        return 16

class AI17(AI):
    def __init__(self, role, kwargs):
        AI.__init__(self, role, kwargs)
        self.score_normalizer = 1000.0
    def observation(self):
        next_mover = self.nextMover()
        legal_move_hexes = self.legalMoveHexes(next_mover)
        phase_indicator = 0.9**(self.maxPhases-1-self.phaseCount)
        normalized_score = self.score / self.score_normalizer
        return np.stack( [
                            self.feature(moverFeatureFactory(next_mover),"unit"),
                            self.feature(canMoveFeature,"unit"),
                            self.feature(legalMoveFeatureFactory(legal_move_hexes),"hex"),
                            self.feature(blueUnitFeature,"unit"), 
                            self.feature(redUnitFeature,"unit"),
                            self.feature(unitTypeFeatureFactory("infantry"),"unit"),
                            self.feature(unitTypeFeatureFactory("mechinf"),"unit"),
                            self.feature(unitTypeFeatureFactory("armor"),"unit"),
                            self.feature(unitTypeFeatureFactory("artillery"),"unit"),
                            self.feature(terrainFeatureFactory("clear"),"hex"),
                            self.feature(terrainFeatureFactory("water"),"hex"),
                            self.feature(terrainFeatureFactory("rough"),"hex"),
                            self.feature(terrainFeatureFactory("urban"),"hex"),
                            self.feature(cityOwnerFeatureFactory("blue"),"owner"),
                            self.feature(cityOwnerFeatureFactory("red"),"owner"),
                            self.feature(constantFeatureFactory(phase_indicator),"hex"),
                            self.feature(constantFeatureFactory(normalized_score),"hex")
                         ] )
    def legalMoveHexes(self, mover):
        result = {}
        if mover:
            fireTargets = mover.findFireTargets(self.unitData)
            for unt in fireTargets:
                result[unt.hex.id] = True
            moveTargets = mover.findMoveTargets(self.mapData, self.unitData)
            for hex in moveTargets:
                result[hex.id] = True
        return result
    def getNFeatures(self):
        return 17
    
class AI18(AI):
    def __init__(self, role, kwargs):
        AI.__init__(self, role, kwargs)
    def observation(self):
        next_mover = self.nextMover()
        legal_move_hexes = self.legalMoveHexes(next_mover)
        phase_indicator = 0.9**self.phaseCount
        normalized_score = self.score/1000.0
        return np.stack( [
                            self.feature(moverFeatureFactory(next_mover),"unit"),
                            self.feature(canMoveFeature,"unit"),
                            self.feature(blueUnitFeature,"unit"), 
                            self.feature(redUnitFeature,"unit"),
                            self.feature(unitTypeFeatureFactory("infantry"),"unit"),
                            self.feature(unitTypeFeatureFactory("mechinf"),"unit"),
                            self.feature(unitTypeFeatureFactory("armor"),"unit"),
                            self.feature(unitTypeFeatureFactory("artillery"),"unit"),
                            self.feature(terrainFeatureFactory("clear"),"hex"),
                            self.feature(terrainFeatureFactory("water"),"hex"),
                            self.feature(terrainFeatureFactory("rough"),"hex"),
                            self.feature(terrainFeatureFactory("urban"),"hex"),
                            self.feature(terrainFeatureFactory("marsh"),"hex"),
                            self.feature(terrainFeatureFactory("unused"),"hex"),
                            self.feature(cityOwnerFeatureFactory("blue"),"owner"),
                            self.feature(cityOwnerFeatureFactory("red"),"owner"),
                            self.feature(constantFeatureFactory(phase_indicator),"hex"),
                            self.feature(constantFeatureFactory(normalized_score),"hex")
                         ] )
    def legalMoveHexes(self, mover):
        result = {}
        if mover:
            fireTargets = mover.findFireTargets(self.unitData)
            for unt in fireTargets:
                result[unt.hex.id] = True
            moveTargets = mover.findMoveTargets(self.mapData, self.unitData)
            for hex in moveTargets:
                result[hex.id] = True
        return result
    def getNFeatures(self):
        return 18



class AI18Fixed(AI18):
    def __init__(self, role, kwargs):
        AI18.__init__(self, role, kwargs)

        rewart_name = kwargs.get("rewart", "boron")
        self._rewart_kwargs = {
            k: kwargs[k]
            for k in ("scale", "gamma", "eta", "kappa", "tau_blue", "tau_red", "mu_t", "mu_z")
            if k in kwargs
        }
        if rewart_name == "signed_score":
            self.rewart_class = SignedScoreRewArt
        elif rewart_name == "signed_potential":
            self.rewart_class = PotentialShapingRewArt
        elif rewart_name == "boron":
            self.rewart_class = BoronRewArt
        else:
            raise ValueError(f"Unknown rewart class: {rewart_name}")

        
        if rewart_name == "signed_potential":
            self.rewArt = self.rewart_class(self.role, **self._rewart_kwargs) 
        else:
            self.rewArt = self.rewart_class(self.role)
        

        # Step 4 Per-phase unit activation order shuffling + slot tracking
        self.randomize_activation_order = bool(kwargs.get("randomize_order", False))
        self._slot_seed = int(kwargs.get("slot_seed", 42))
        self.slot_rng = random.Random(self._slot_seed)
        self.phase_unit_order = []
        self._last_slot_index = -1
        self._last_mover_id = ""

    def nextMover(self):
        if self.phase_unit_order:
            for un in self.phase_unit_order:
                if un.faction == self.role and not self.attempted_moveD.get(un.uniqueId, False) and not un.ineffective:
                    return un
            return None
        return super().nextMover()

    

    def process(self, message, response_fn):
        msgD = json.loads(message)

        # Detect start of a new move phase BEFORE super().process() sets self.phase = "move"
        starting_new_move_phase = (
            msgD["type"] == "observation"
            and not msgD["observation"]["status"]["isTerminal"]
            and msgD["observation"]["status"]["onMove"] == self.role
            and not msgD["observation"]["status"]["setupMode"]
            and self.phase != "move"
        )

        res = super().process(message, response_fn)

        if (
            msgD["type"] == "observation"
            and isinstance(self.rewArt, PotentialShapingRewArt)
            and not self.rewArt._phi_initialized
            and not self.last_terminal
        ):
            self.rewArt.initialize_phi(self.unitData, 
                                       city_owners=getattr(self, "city_owners", None))

        if msgD['type'] == "parameters":
            if self.rewart_class is PotentialShapingRewArt:
                self.rewArt = PotentialShapingRewArt(self.role, **self._rewart_kwargs)
                self.rewArt.reset_map(self.mapData)
            self.phase_unit_order = []
            score_config = msgD['parameters'].get('score', {})
            total_scenario_cityScore = float(score_config.get('cityScore', 24))
            loss_penalty = abs(float(score_config.get('lossPenalty', -2)))
            red_initial_strength = sum(unt.currentStrength for unt in self.unitData.units() if unt.faction == "red")
            blue_initial_strength = sum(unt.currentStrength for unt in self.unitData.units() if unt.faction == "blue")
            # Calculate the maximum possible score based on the initial strengths and city score    
            max_combat = max(red_initial_strength, blue_initial_strength * loss_penalty)
            self.max_abs_score = max(1.0, total_scenario_cityScore * max(1, self.maxPhases) + max_combat)
        elif starting_new_move_phase:
            friendly = [u for u in self.unitData.units() if u.faction == self.role and not u.ineffective]
            if self.randomize_activation_order:
                self.slot_rng.shuffle(friendly)
            self.phase_unit_order = friendly
        return res
             

    def observation(self):
        next_mover = self.nextMover()
        legal_move_hexes = self.legalMoveHexes(next_mover)
        phase_indicator = 0.9**self.phaseCount
        role_sign = -1.0 if self.role=="red" else 1.0
        max_abs_score = getattr(self, 'max_abs_score', 1200.0)  # Default to 1200 if not set
        normalized_score = float(np.clip(0.5 + 0.5 * (role_sign * self.score / max_abs_score), 0.0, 1.0))
        # normalized_score = float(0.5 + 0.5 * np.tanh(role_sign * self.score / max_abs_score)) # Using tanh for smoother normalization
        return np.stack( [
                            self.feature(moverFeatureFactory(next_mover),"unit"),
                            self.feature(yetToActFeatureFactory(self),"unit"), # Added yet-to-act feature
                            self.feature(blueUnitFeature,"unit"), 
                            self.feature(redUnitFeature,"unit"),
                            self.feature(unitTypeFeatureFactory("infantry"),"unit"),
                            self.feature(unitTypeFeatureFactory("mechinf"),"unit"),
                            self.feature(unitTypeFeatureFactory("armor"),"unit"),
                            self.feature(unitTypeFeatureFactory("artillery"),"unit"),
                            self.feature(terrainFeatureFactory("clear"),"hex"),
                            self.feature(terrainFeatureFactory("water"),"hex"),
                            self.feature(terrainFeatureFactory("rough"),"hex"),
                            self.feature(terrainFeatureFactory("urban"),"hex"),
                            self.feature(terrainFeatureFactory("marsh"),"hex"),
                            self.feature(legalMoveFeatureFactory(legal_move_hexes), "hex"), #Added legal move feature
                            self.feature(cityOwnerFeatureFactory("blue"),"owner"),
                            self.feature(cityOwnerFeatureFactory("red"),"owner"),
                            self.feature(constantFeatureFactory(phase_indicator),"hex"),
                            self.feature(constantFeatureFactory(normalized_score),"hex")
                            ] )

    def updateLocalState(self, obs):
        for unitObs in obs['units']:
            uniqueId = unitObs['faction'] + " " + unitObs['longName']
            un = self.unitData.unitIndex[ uniqueId ]
            un.partialObsUpdate( unitObs, self.unitData, self.mapData )
        self.score = obs['status']['score']
        self.last_terminal = obs['status']['isTerminal']
        self.city_owners = obs['status']['cityOwner']

    def action_result(self):
        role_sign = -1.0 if self.role=="red" else 1.0
        raw_step_delta = role_sign * (self.score - self.last_score)
        self.last_score = self.score
        if isinstance(self.rewArt, PotentialShapingRewArt):
            step_reward = self.rewArt.engineeredReward(
                raw_step_delta,
                self.unitData,
                self.last_terminal,
                city_owners=getattr(self, "city_owners", None),
            )
            phi_pre = float(self.rewArt.last_phi_pre)
        else:
            step_reward = self.rewArt.engineeredReward(raw_step_delta, 
                                                       self.unitData, self.last_terminal)
            phi_pre = 0.0
        info = {
            "score": self.last_score,
            "slot_index": self._last_slot_index,
            "mover_id": self._last_mover_id,
            "phi_pre": phi_pre
        }
        return (self.observation(), step_reward, self.last_terminal, info)

    def actionMessageDiscrete(self, action):
        mover = self.nextMover()
        if mover is not None:
            # 0-based count of friendly units that already acted this phase (0..8)
            self._last_slot_index = sum(1 for acted in self.attempted_moveD.values() if acted)
            self._last_mover_id = mover.uniqueId
        else:
            self._last_slot_index = -1
            self._last_mover_id = ""
        return super().actionMessageDiscrete(action)

    
async def client(ai, uri):
    async with websockets.connect(uri) as websocket:
        while True:
            message = await websocket.recv()
            print(f"Message received by AI over websocket: {message[:100]}")
            result = ai.process(message)
            if result:
                await websocket.send( result )

def strengthUnitFeature(unt, faction):
    if not unt.ineffective and unt.faction == faction:
        return unt.currentStrength/100.0
    else:
        return 0.0
        
def blueUnitFeature(unt):
    return strengthUnitFeature(unt,"blue")
    
def redUnitFeature(unt):
    return strengthUnitFeature(unt,"red")

def canMoveFeature(unt):
    if not unt.ineffective and unt.canMove:
        return 1.0
    else:
        return 0.0

def yetToActFeatureFactory(ai_obj):
    def inner(unt):
        if not unt.ineffective and unt.faction == ai_obj.role:
            return 0.0 if ai_obj.attempted_moveD.get(unt.uniqueId, False) else 1.0
        return 0.0
    return inner
    
def moverFeatureFactory(moving_unit):
    def inner(unt):
        if unt==moving_unit:
            return 1.0
        return 0.0
    return inner

def unitTypeFeatureFactory(type):
    def inner(unt):
        if unt.type == type:
            return 1.0
        return 0.0
    return inner

def terrainFeatureFactory(terrain):
    def inner(hex):
        if hex.terrain == terrain:
            return 1.0
        return 0.0
    return inner 

def cityOwnerFeatureFactory(faction):
    def inner(hex, owners):
        if hex in owners and owners[hex]==faction:
            return 1.0
        return 0.0
    return inner

def legalMoveFeatureFactory(legal_move_hexes):
    def inner(hex):
        if hex.id in legal_move_hexes:
            return 1.0
        return 0.0
    return inner

def constantFeatureFactory(value):
    def inner(hex):
        return value
    return inner

def nnetObservation(paramD, obsD):
    mapData = map.MapData()
    unitData = unit.UnitData()        
    map.fromPortable(paramD['map'], mapData)
    unit.fromPortable(paramD['units'], unitData, mapData)

    def _nextMover():
        movingFaction = obsD["status"]["onMove"]
        for un in unitData.units():
            if un.faction==movingFaction and un.canMove and not un.ineffective:
                return un
        return None

    def _legalMoveHexes(mover):
        result = {}
        if mover:
            fireTargets = mover.findFireTargets(unitData)
            for unt in fireTargets:
                result[unt.hex.id] = True
            moveTargets = mover.findMoveTargets(mapData, unitData)
            for hex in moveTargets:
                result[hex.id] = True
        return result

    def _feature(fn, type):
        count = 0
        arrayIndex = {}
        inverseIndex = []
        for hexId in mapData.hexIndex:
            arrayIndex[hexId] = count
            inverseIndex.append(hexId)
            count += 1
        dim = mapData.getDimensions()
        mat = np.zeros((dim['height'],dim['width']))
        if type=="hex":
            for hexId in mapData.hexIndex:
                hex = mapData.hexIndex[hexId]
                mat[hex.y_offset, hex.x_offset] = fn(hex)
        elif type=="unit":
            for unitId in unitData.unitIndex:
                unt = unitData.unitIndex[unitId]
                hex = unt.hex
                if hex:
                    mat[hex.y_offset, hex.x_offset] = fn(unt)
        else: # type=="owner"
            city_owners = obsD['status']['cityOwner']
            for hexId in city_owners:
                hex = mapData.hexIndex[hexId]
                mat[hex.y_offset, hex.x_offset] = fn(hexId, city_owners)
        return mat

    maxPhases = paramD['score']['maxPhases']
    phaseCount = obsD['status']['phaseCount']

    next_mover = _nextMover()
    legal_move_hexes = _legalMoveHexes(next_mover)
    phase_indicator = 0.9**(maxPhases-1-phaseCount)
    return np.stack( [
                        _feature(moverFeatureFactory(next_mover),"unit"),
                        _feature(canMoveFeature,"unit"),
                        _feature(legalMoveFeatureFactory(legal_move_hexes),"hex"),
                        _feature(blueUnitFeature,"unit"), 
                        _feature(redUnitFeature,"unit"),
                        _feature(unitTypeFeatureFactory("infantry"),"unit"),
                        _feature(unitTypeFeatureFactory("mechinf"),"unit"),
                        _feature(unitTypeFeatureFactory("armor"),"unit"),
                        _feature(unitTypeFeatureFactory("artillery"),"unit"),
                        _feature(terrainFeatureFactory("clear"),"hex"),
                        _feature(terrainFeatureFactory("water"),"hex"),
                        _feature(terrainFeatureFactory("rough"),"hex"),
                        _feature(terrainFeatureFactory("urban"),"hex"),
                        _feature(cityOwnerFeatureFactory("blue"),"owner"),
                        _feature(cityOwnerFeatureFactory("red"),"owner"),
                        _feature(constantFeatureFactory(phase_indicator),"hex")
                        ] )
    
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("faction")
    parser.add_argument("--uri")
    args = parser.parse_args()
    
    ai = AI(args.faction)
    uri = args.uri
    if not uri:
        uri = "ws://localhost:9999"
    asyncio.get_event_loop().run_until_complete(client(ai, uri))
