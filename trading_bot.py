import asyncio
import time
from typing import Dict, List, Optional
from datetime import datetime
from loguru import logger
from dataclasses import dataclass
from config import config
from exchange_connector import exchange_connector
from strategies import strategy_manager, TradingStrategy
from notifications import NotificationManager

@dataclass
class Position:
    """Represents a trading position"""
    symbol: str
    exchange: str
    side: str  # 'long' or 'short'
    size: float
    entry_price: float
    current_price: float
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    timestamp: datetime = None
    strategy: str = ""
    
    def __post_init__(self):
        if self.timestamp is None:
            self.timestamp = datetime.now()
    
    @property
    def pnl(self) -> float:
        """Calculate unrealized PnL"""
        if self.side == 'long':
            return (self.current_price - self.entry_price) * self.size
        else:
            return (self.entry_price - self.current_price) * self.size
    
    @property
    def pnl_percentage(self) -> float:
        """Calculate PnL percentage"""
        if self.entry_price == 0:
            return 0.0
        return (self.pnl / (self.entry_price * self.size)) * 100

class RiskManager:
    """Handles risk management for the trading bot"""
    
    def __init__(self):
        self.max_positions = config.max_positions
        self.risk_percentage = config.risk_percentage
        self.max_daily_loss = 10.0  # Maximum daily loss percentage
        self.daily_pnl = 0.0
        self.daily_trades = 0
        self.last_reset_date = datetime.now().date()
    
    def reset_daily_stats(self):
        """Reset daily statistics"""
        current_date = datetime.now().date()
        if current_date != self.last_reset_date:
            self.daily_pnl = 0.0
            self.daily_trades = 0
            self.last_reset_date = current_date
            logger.info("Daily statistics reset")
    
    def can_open_position(self, positions: Dict[str, Position]) -> bool:
        """Check if we can open a new position"""
        self.reset_daily_stats()
        
        # Check maximum positions
        if len(positions) >= self.max_positions:
            logger.warning(f"Maximum positions ({self.max_positions}) reached")
            return False
        
        # Check daily loss limit
        if self.daily_pnl <= -self.max_daily_loss:
            logger.warning(f"Daily loss limit ({self.max_daily_loss}%) reached")
            return False
        
        return True
    
    def calculate_position_size(self, exchange: str, symbol: str, balance: float) -> float:
        """Calculate position size based on risk management"""
        try:
            ticker = exchange_connector.get_ticker(exchange, symbol)
            if not ticker:
                return 0.0
            
            current_price = ticker['last']
            risk_amount = balance * (self.risk_percentage / 100)
            position_size = risk_amount / current_price
            
            return round(position_size, 6)
            
        except Exception as e:
            logger.error(f"Error calculating position size: {str(e)}")
            return 0.0
    
    def calculate_stop_loss(self, entry_price: float, side: str, atr: float = None) -> float:
        """Calculate stop loss price"""
        stop_loss_percentage = 0.02  # 2% stop loss
        
        if side == 'long':
            return entry_price * (1 - stop_loss_percentage)
        else:
            return entry_price * (1 + stop_loss_percentage)
    
    def calculate_take_profit(self, entry_price: float, side: str) -> float:
        """Calculate take profit price"""
        take_profit_percentage = 0.04  # 4% take profit (2:1 risk-reward)
        
        if side == 'long':
            return entry_price * (1 + take_profit_percentage)
        else:
            return entry_price * (1 - take_profit_percentage)

class TradingBot:
    """Main trading bot class"""
    
    def __init__(self):
        self.is_running = False
        self.positions: Dict[str, Position] = {}
        self.risk_manager = RiskManager()
        self.notification_manager = NotificationManager()
        self.last_signal_check = 0
        self.signal_check_interval = 60  # Check signals every 60 seconds
        
    async def start(self):
        """Start the trading bot"""
        logger.info("Starting trading bot...")
        
        # Connect to default exchange
        if not exchange_connector.connect_exchange(config.default_exchange):
            logger.error(f"Failed to connect to {config.default_exchange}")
            return
        
        self.is_running = True
        logger.info(f"Trading bot started in {config.trading_mode} mode")
        
        # Send startup notification
        await self.notification_manager.send_message(
            f"🤖 Trading Bot Started\nMode: {config.trading_mode}\nExchange: {config.default_exchange}"
        )
        
        # Main trading loop
        while self.is_running:
            try:
                await self.trading_loop()
                await asyncio.sleep(1)  # Small delay to prevent excessive CPU usage
            except Exception as e:
                logger.error(f"Error in trading loop: {str(e)}")
                await asyncio.sleep(5)
    
    async def stop(self):
        """Stop the trading bot"""
        logger.info("Stopping trading bot...")
        self.is_running = False
        
        # Close all positions if in live mode
        if config.is_live_trading:
            await self.close_all_positions()
        
        # Disconnect from exchanges
        exchange_connector.disconnect_all()
        
        # Send shutdown notification
        await self.notification_manager.send_message("🛑 Trading Bot Stopped")
        
        logger.info("Trading bot stopped")
    
    async def trading_loop(self):
        """Main trading loop"""
        current_time = time.time()
        
        # Update position prices
        await self.update_positions()
        
        # Check for stop loss and take profit
        await self.check_exit_conditions()
        
        # Check for new signals
        if current_time - self.last_signal_check >= self.signal_check_interval:
            await self.check_signals()
            self.last_signal_check = current_time
    
    async def update_positions(self):
        """Update current prices for all positions"""
        for position_key, position in self.positions.items():
            try:
                ticker = exchange_connector.get_ticker(position.exchange, position.symbol)
                if ticker:
                    position.current_price = ticker['last']
            except Exception as e:
                logger.error(f"Error updating position {position_key}: {str(e)}")
    
    async def check_exit_conditions(self):
        """Check stop loss and take profit conditions"""
        positions_to_close = []
        
        for position_key, position in self.positions.items():
            should_close = False
            reason = ""
            
            # Check stop loss
            if position.stop_loss:
                if (position.side == 'long' and position.current_price <= position.stop_loss) or \
                   (position.side == 'short' and position.current_price >= position.stop_loss):
                    should_close = True
                    reason = "Stop Loss"
            
            # Check take profit
            if position.take_profit and not should_close:
                if (position.side == 'long' and position.current_price >= position.take_profit) or \
                   (position.side == 'short' and position.current_price <= position.take_profit):
                    should_close = True
                    reason = "Take Profit"
            
            if should_close:
                positions_to_close.append((position_key, reason))
        
        # Close positions
        for position_key, reason in positions_to_close:
            await self.close_position(position_key, reason)
    
    async def check_signals(self):
        """Check for new trading signals"""
        try:
            signals = strategy_manager.get_all_signals()
            
            for strategy_key, signal in signals.items():
                if signal in ['buy', 'sell']:
                    await self.process_signal(strategy_key, signal)
                    
        except Exception as e:
            logger.error(f"Error checking signals: {str(e)}")
    
    async def process_signal(self, strategy_key: str, signal: str):
        """Process a trading signal"""
        try:
            # Parse strategy key to get symbol and exchange
            parts = strategy_key.split('_')
            if len(parts) < 3:
                logger.error(f"Invalid strategy key format: {strategy_key}")
                return
            
            symbol = parts[1]
            exchange = parts[2]
            
            # Check if we already have a position for this symbol
            position_key = f"{symbol}_{exchange}"
            if position_key in self.positions:
                logger.info(f"Already have position for {symbol} on {exchange}")
                return
            
            # Check risk management
            if not self.risk_manager.can_open_position(self.positions):
                return
            
            # Get account balance
            balance = exchange_connector.get_balance(exchange)
            if not balance:
                logger.error(f"Could not get balance for {exchange}")
                return
            
            base_balance = balance.get('free', {}).get(config.base_currency, 0)
            if base_balance < 10:  # Minimum balance check
                logger.warning(f"Insufficient balance: {base_balance} {config.base_currency}")
                return
            
            # Calculate position size
            position_size = self.risk_manager.calculate_position_size(exchange, symbol, base_balance)
            if position_size <= 0:
                logger.error(f"Invalid position size calculated: {position_size}")
                return
            
            # Place order
            side = 'buy' if signal == 'buy' else 'sell'
            order = exchange_connector.place_order(exchange, symbol, 'market', side, position_size)
            
            if order and order.get('id'):
                # Create position
                entry_price = order.get('price', order.get('average', 0))
                if not entry_price:
                    ticker = exchange_connector.get_ticker(exchange, symbol)
                    entry_price = ticker['last'] if ticker else 0
                
                position = Position(
                    symbol=symbol,
                    exchange=exchange,
                    side='long' if signal == 'buy' else 'short',
                    size=position_size,
                    entry_price=entry_price,
                    current_price=entry_price,
                    strategy=strategy_key
                )
                
                # Set stop loss and take profit
                position.stop_loss = self.risk_manager.calculate_stop_loss(entry_price, position.side)
                position.take_profit = self.risk_manager.calculate_take_profit(entry_price, position.side)
                
                self.positions[position_key] = position
                
                # Update daily stats
                self.risk_manager.daily_trades += 1
                
                # Send notification
                await self.notification_manager.send_message(
                    f"📈 Position Opened\n"
                    f"Symbol: {symbol}\n"
                    f"Side: {position.side}\n"
                    f"Size: {position_size}\n"
                    f"Price: {entry_price}\n"
                    f"Strategy: {strategy_key}"
                )
                
                logger.info(f"Opened {position.side} position for {symbol}: {position_size} @ {entry_price}")
            
        except Exception as e:
            logger.error(f"Error processing signal {strategy_key} - {signal}: {str(e)}")
    
    async def close_position(self, position_key: str, reason: str = "Manual"):
        """Close a position"""
        try:
            if position_key not in self.positions:
                logger.error(f"Position {position_key} not found")
                return
            
            position = self.positions[position_key]
            
            # Place closing order
            close_side = 'sell' if position.side == 'long' else 'buy'
            order = exchange_connector.place_order(
                position.exchange, position.symbol, 'market', close_side, position.size
            )
            
            if order and order.get('id'):
                # Calculate final PnL
                final_pnl = position.pnl
                
                # Update daily PnL
                self.risk_manager.daily_pnl += position.pnl_percentage
                
                # Remove position
                del self.positions[position_key]
                
                # Send notification
                await self.notification_manager.send_message(
                    f"📉 Position Closed\n"
                    f"Symbol: {position.symbol}\n"
                    f"Side: {position.side}\n"
                    f"PnL: {final_pnl:.2f} ({position.pnl_percentage:.2f}%)\n"
                    f"Reason: {reason}"
                )
                
                logger.info(f"Closed {position.side} position for {position.symbol}: PnL {final_pnl:.2f} ({reason})")
            
        except Exception as e:
            logger.error(f"Error closing position {position_key}: {str(e)}")
    
    async def close_all_positions(self):
        """Close all open positions"""
        position_keys = list(self.positions.keys())
        for position_key in position_keys:
            await self.close_position(position_key, "Bot Shutdown")
    
    def get_portfolio_summary(self) -> Dict:
        """Get portfolio summary"""
        total_pnl = sum(pos.pnl for pos in self.positions.values())
        total_pnl_percentage = sum(pos.pnl_percentage for pos in self.positions.values())
        
        return {
            'total_positions': len(self.positions),
            'total_pnl': total_pnl,
            'total_pnl_percentage': total_pnl_percentage,
            'daily_pnl': self.risk_manager.daily_pnl,
            'daily_trades': self.risk_manager.daily_trades,
            'positions': [{
                'symbol': pos.symbol,
                'side': pos.side,
                'size': pos.size,
                'entry_price': pos.entry_price,
                'current_price': pos.current_price,
                'pnl': pos.pnl,
                'pnl_percentage': pos.pnl_percentage,
                'strategy': pos.strategy
            } for pos in self.positions.values()]
        }

# Global trading bot instance
trading_bot = TradingBot()