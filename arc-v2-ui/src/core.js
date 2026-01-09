// Core state management and visual transitions

const States = {
    IDLE: 'idle',
    EXECUTING: 'executing',
    COMPLETE: 'complete',
    ERROR: 'error'
};

let currentState = States.IDLE;

function setState(newState) {
    // Remove previous state class
    document.body.classList.remove(currentState);

    currentState = newState;

    // Add new state class
    document.body.classList.add(currentState);

    console.log('State changed to:', newState);
}

function setIdleState() {
    setState(States.IDLE);
}

function setExecutingState() {
    setState(States.EXECUTING);
}

function setCompleteState() {
    setState(States.COMPLETE);

    // Create pulse effect
    createPulse();

    // Return to idle after brief delay
    setTimeout(() => {
        setIdleState();
    }, 500);
}

function setErrorState() {
    setState(States.ERROR);

    // Return to idle after delay
    setTimeout(() => {
        setIdleState();
    }, 2000);
}

function createPulse() {
    const coreContainer = document.querySelector('.core-container');
    const pulse = document.createElement('div');
    pulse.className = 'pulse-ring';
    coreContainer.appendChild(pulse);

    // Remove after animation
    setTimeout(() => {
        pulse.remove();
    }, 500);
}

// Initialize in idle state
setIdleState();

// Export state functions
window.arcCore = {
    setIdleState,
    setExecutingState,
    setCompleteState,
    setErrorState
};
